"""The endpoints an evaluation outside the coordinator's process relies on, and the
eval-only ignore list. Real Orchestrator + API over a FakeSailClient (UNIT TEST MOCK)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from hindsight.config import HindsightConfig
from hindsight.sources.base import SessionEvent
from tests.unit.test_ask import AnswerSail, seed_proposal
from tests.unit.test_orchestrator_flow import scripted_model_fn


@pytest.fixture()
def app(tmp_path):
    from hindsight.api import create_app
    from hindsight.orchestrator import Orchestrator

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n")
    cfg = HindsightConfig(project_dir=repo, hindsight_home=tmp_path / "hs")
    cfg.experiments.ignored_user_messages = ["Thanks. Go ahead."]
    orch = Orchestrator(cfg, model_fn=scripted_model_fn("{}"), sail=AnswerSail())
    yield TestClient(create_app(orch)), orch
    orch.shutdown()


def test_a_session_with_nothing_going_on_is_quiet(app):
    client, _ = app
    r = client.get("/sessions/s-none/quiet")
    assert r.status_code == 200
    assert r.json() == {"quiet": True, "why": ""}


def test_an_active_run_is_not_quiet(app):
    client, orch = app
    run_id = orch.store.create_run("s1", 1, ["R1"])
    orch.store.transition_run(run_id, "PLANNED", "seed")
    out = client.get("/sessions/s1/quiet").json()
    assert out["quiet"] is False
    assert "run" in out["why"]


def test_deliveries_say_when_the_agent_got_them(app):
    client, orch = app
    proposal_id = seed_proposal(orch)
    orch.store.save_nudge("n-1", proposal_id, "user", "a design")
    orch.store.mark_nudge_shown("n-1", "plugin_toast")
    rows = client.get("/sessions/s1/deliveries").json()["deliveries"]
    assert [(d["id"], d["proposal_id"], d["agent_sent_at"]) for d in rows] == [
        ("n-1", proposal_id, None)]
    client.post("/deliveries/n-1/sent")
    rows = client.get("/sessions/s1/deliveries").json()["deliveries"]
    assert rows[0]["agent_sent_at"] is not None


def test_the_simulated_reply_never_becomes_a_turn(app):
    _, orch = app
    decision = orch.handle_event(SessionEvent(
        kind="user_message", session_id="s1", turn_id="m1",
        messages=[{"role": "user", "text": "Thanks. Go ahead."}]))
    orch.flush()
    assert decision.action == "ignored"
    assert orch.store.latest_turn("s1") is None


def test_up_reads_a_config_outside_the_project(tmp_path):
    from hindsight.config import load_config
    project = tmp_path / "app"
    project.mkdir()
    conf = tmp_path / "hs.toml"
    conf.write_text('[experiments]\nignored_user_messages = ["ok"]\n')
    cfg = load_config(project, conf)
    assert cfg.project_dir == project.resolve()
    assert cfg.experiments.ignored_user_messages == ["ok"]


def test_a_forced_review_says_yes_once_from_its_turn(tmp_path):
    from types import SimpleNamespace

    from hindsight.orchestrator import Orchestrator
    turns = {"n": 1}
    kv: dict = {}
    fake = SimpleNamespace(
        cfg=SimpleNamespace(experiments=SimpleNamespace(force_review_at_turn=3)),
        store=SimpleNamespace(kv_get=kv.get, kv_set=kv.__setitem__,
                              latest_turn=lambda sid: {"n": turns["n"]}))
    assert Orchestrator._forced_reviewer(fake, "s") is None
    turns["n"] = 3
    fn = Orchestrator._forced_reviewer(fake, "s")
    assert '"call_background": true' in fn("p")
    turns["n"] = 4
    assert Orchestrator._forced_reviewer(fake, "s") is None


def test_the_design_path_goes_around_a_private_hindsight_folder(tmp_path):
    from hindsight.design_folder import design_dir
    shared = tmp_path / "shared-designs"
    shared.mkdir()
    home = tmp_path / "private-home"
    home.mkdir()
    (home / "designs").symlink_to(shared)
    assert design_dir(home, "H-1") == shared.resolve() / "H-1"


def test_only_this_projects_events_are_taken(app, tmp_path):
    """Every OpenCode project with the plugin posts to the same coordinator; an event
    from another folder, or from an old plugin that names no folder, is ignored."""
    client, orch = app
    msg = {"kind": "user_message", "session_id": "s-mine", "turn_id": "m1",
           "messages": [{"role": "user", "text": "hello"}]}
    other = dict(msg, session_id="s-other", project=str(tmp_path / "elsewhere"))
    old = dict(msg, session_id="s-old")
    assert client.post("/events", json=other).json()["action"] == "ignored_other_project"
    assert client.post("/events", json=old).json()["action"] == "ignored_other_project"
    mine = dict(msg, project=str(orch.cfg.project_dir) + "/")
    assert client.post("/events", json=mine).json()["action"] != "ignored_other_project"
    orch.flush(timeout=5.0)
    ids = {r["id"] for r in orch.store._query("SELECT id FROM sessions")}
    assert "s-mine" in ids and not ids & {"s-other", "s-old"}
