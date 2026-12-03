"""Delivery and dismissal-memory tests. All model dependencies are injected fakes (UNIT TEST MOCKS)."""

from __future__ import annotations

import time

import pytest

from hindsight.config import HindsightConfig
from hindsight.delivery import DeliveryManager, dismissal_fingerprint
from hindsight.store import Store


@pytest.fixture()
def env(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n")
    cfg = HindsightConfig(project_dir=repo, hindsight_home=tmp_path / "hs")
    store = Store(cfg.db_path)
    yield cfg, store
    store.close()


def nudge_fn(text="A background redesign is ready: shared counts now work."):
    def fn(prompt: str) -> str:
        fn.prompt = prompt
        return text

    fn.prompt = ""
    return fn


def seed_ready_run(store, *, session_id="s1", strategy="clean_rewrite",
                   assumptions=None) -> tuple[str, str]:
    """A READY_TO_DELIVER run with a winner proposal. Returns (run_id, proposal_id)."""
    run_id = store.create_run(session_id, 1, ["R1"])
    store.transition_run(run_id, "PLANNED", "seed")
    store.transition_run(run_id, "LAUNCHED", "seed")
    store.transition_run(run_id, "SELECTING", "seed")
    ex_id = store.create_exploration(
        session_id, strategy, "pi", "t1", 1, {"target_ids": ["R1"]},
        run_id=run_id)
    store.transition_exploration(ex_id, "PROVISIONING", "seed")
    store.transition_exploration(ex_id, "RUNNING", "seed")
    store.transition_exploration(ex_id, "TESTING", "seed")
    store.transition_exploration(ex_id, "GATING", "seed")
    store.transition_exploration(ex_id, "NUDGE_READY", "seed")
    summary = {"summary": "moved counts to a shared store"}
    if assumptions is not None:
        summary["assumptions"] = assumptions
    proposal_id = store.save_proposal(
        ex_id, "--- a/app.py\n+++ b/app.py\n", summary,
        {"files": 2, "added": 30, "removed": 4})
    store.set_proposal_selection(proposal_id, True, [], [])
    store.set_run_winner(run_id, proposal_id)
    store.transition_run(run_id, "READY_TO_DELIVER", "seed")
    # Recent activity so the user is not "away".
    turn_id = store.start_turn(session_id, 1, "m1", "c1")
    store.complete_turn(turn_id, "ok", "c1")
    return run_id, proposal_id


def test_dismissal_is_remembered_for_the_next_design_review(env):
    from hindsight.design_review import run_dismissed_key

    cfg, store = env
    run_id, proposal_id = seed_ready_run(store)
    dm = DeliveryManager(cfg, store, nudge_fn())
    assert dm.maybe_deliver("s1")[0]["outcome"] == "delivered"

    dm.record_dismissal(proposal_id, "wrong_direction")

    assert store.kv_get(run_dismissed_key(run_id)) == "wrong_direction"




def test_missing_winner_drops_honestly(env):
    cfg, store = env
    run_id, _ = seed_ready_run(store)
    store._exec("UPDATE runs SET winner_proposal_id=NULL WHERE id=?", (run_id,))
    dm = DeliveryManager(cfg, store, nudge_fn())
    decisions = dm.maybe_deliver("s1")
    assert decisions[0]["outcome"] == "dropped"
    assert store.get_run(run_id)["state"] == "DROPPED_STALE"


def test_delivery_nudge_prompt_mentions_only_facts():
    from hindsight.prompts import load
    text = load("delivery_nudge_audit")
    assert "{reason}" in text and "{assumptions}" in text


def test_delivery_keeps_the_winners_box_for_questions(env):
    from hindsight.resume import WorkerResume

    cfg, store = env
    run_id, proposal_id = seed_ready_run(store)
    ex_id = store.get_proposal(proposal_id)["exploration_id"]
    store.set_box_id(ex_id, "worker-box")
    terminated = []

    class Sail:
        def terminate(self, box_id):
            terminated.append(box_id)

    dm = DeliveryManager(cfg, store, nudge_fn())
    dm.resume = WorkerResume(cfg, store, Sail())
    assert dm.maybe_deliver("s1")[0]["outcome"] == "delivered"
    assert store.kept_box("s1")["box_id"] == "worker-box"
    assert terminated == []


def test_new_message_is_never_sent_past(env):
    """retry_final: without a selector to send it back to, it holds rather
    than sends."""
    cfg, store = env
    cfg.experiments.late_messages = "retry_final"
    run_id, proposal_id = seed_ready_run(store)
    turn_id = store.start_turn("s1", 2, "m2", "c2")
    store.add_messages("s1", turn_id, [
        {"id": "m2", "role": "user", "text": "actually, no", "ts": time.time()}])
    store.complete_turn(turn_id, "ok", "c2")
    dm = DeliveryManager(cfg, store, nudge_fn())
    decisions = dm.maybe_deliver("s1")
    assert decisions[0]["reason"] == "newer_user_message"
    assert store.nudges_shown_count("s1") == 0
    assert store.get_run(run_id)["state"] == "READY_TO_DELIVER"


def test_new_message_is_listed_for_the_agent_by_default(env):
    cfg, store = env
    run_id, _ = seed_ready_run(store)
    turn_id = store.start_turn("s1", 2, "m2", "c2")
    store.add_messages("s1", turn_id, [
        {"id": "m2", "role": "user", "text": "actually, no", "ts": time.time()}])
    store.complete_turn(turn_id, "ok", "c2")
    dm = DeliveryManager(cfg, store, nudge_fn())

    assert dm.maybe_deliver("s1")[0]["outcome"] == "delivered"

    assert store.get_run(run_id)["state"] == "DELIVERED"
    [pending] = store.pending_agent_deliveries("s1")
    assert pending["missed"] == ["actually, no"]
    text = dm.agent_message(pending)
    assert "finished before these user messages" in text and "- actually, no" in text


def test_no_missed_section_when_nothing_was_missed(env):
    cfg, store = env
    seed_ready_run(store)
    dm = DeliveryManager(cfg, store, nudge_fn())
    dm.maybe_deliver("s1")
    [pending] = store.pending_agent_deliveries("s1")
    assert pending["missed"] == []
    assert "built before these messages" not in dm.agent_message(pending)


def test_two_designs_in_a_row_need_no_gap(env):
    cfg, store = env
    dm = DeliveryManager(cfg, store, nudge_fn())
    seed_ready_run(store)
    assert dm.maybe_deliver("s1")[0]["outcome"] == "delivered"
    seed_ready_run(store, strategy="refactor")
    assert dm.maybe_deliver("s1")[0]["outcome"] == "delivered"


def test_a_design_is_released_mid_turn(env):
    """Step 17: messages are stored on arrival, so nothing waits for the turn to end."""
    cfg, store = env
    run_id, _ = seed_ready_run(store)
    store.start_turn("s1", 2, "m2", "c2")
    decisions = DeliveryManager(cfg, store, nudge_fn()).maybe_deliver("s1")
    assert decisions[0]["outcome"] == "delivered"
    assert store.get_run(run_id)["state"] == "DELIVERED"


def test_agent_message_is_a_pointer_not_a_diff(env):
    """Step 18: what changed, the folder, REPORT.md, unseen messages, the tools."""
    from hindsight.delivery import render_agent_message
    msg = render_agent_message("It splits the store.", "/hs/designs/p-1", "p-1",
                               missed=["log every write"])
    assert "not from the user" in msg and "It splits the store." in msg
    assert "/hs/designs/p-1/code" in msg and "/hs/designs/p-1/REPORT.md" in msg
    assert "log every write" in msg
    assert "hindsight_ask" in msg
    assert "hindsight_diff" not in msg and "hindsight_run" not in msg
    assert "work inside /hs/designs/p-1/code" in msg and "imports" in msg
    assert "hindsight_adopt" not in msg and "hindsight_show" not in msg
    assert "```diff" not in msg
    assert "Finish the step you are on first" in msg and "once they agree" in msg


def test_pending_agent_deliveries_until_sent(env):
    cfg, store = env
    seed_ready_run(store)
    DeliveryManager(cfg, store, nudge_fn()).maybe_deliver("s1")
    [item] = store.pending_agent_deliveries("s1")
    assert item["text"] and "a/app.py" in item["patch"]
    assert store.pending_agent_deliveries("other") == []
    assert store.mark_agent_delivery_sent(item["id"])
    assert store.pending_agent_deliveries("s1") == []
    assert not store.mark_agent_delivery_sent(item["id"])


def test_there_is_no_limit_on_deliveries(env):
    cfg, store = env
    dm = DeliveryManager(cfg, store, nudge_fn())
    for _ in range(5):
        seed_ready_run(store)
        assert dm.maybe_deliver("s1")[0]["outcome"] == "delivered"


def test_without_tools_the_message_names_none():
    from hindsight.delivery import render_agent_message

    msg = render_agent_message("s", "/f", "p-1", has_tools=False)
    assert "hindsight_" not in msg and "/f/REPORT.md" in msg and "only its ideas" in msg


def test_description_holds_the_summary_and_the_plan(env):
    cfg, store = env
    run_id, proposal_id = seed_ready_run(store)
    store.set_run_chairman(run_id, {"directive": "combine A and B"})
    text = store.design_description(proposal_id)
    assert "combine A and B" in text
    assert store.design_description("missing") == ""
