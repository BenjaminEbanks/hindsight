"""The read-only dashboard: its wording, its feed parser, and that it only reads."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from hindsight.dashboard import _verdict, create_dashboard, parse_feed
from tests.unit.test_ask import app, seed_proposal  # noqa: F401 - the fixture


def _agent(evt: dict) -> str:
    return json.dumps({"type": "agent", "raw": json.dumps(evt)})


def test_the_feed_reads_as_plain_steps():
    lines = [
        json.dumps({"type": "harness_start", "model": "m"}),
        _agent({"type": "text", "part": {"text": "Now I see it."}}),
        _agent({"type": "tool_use", "part": {"tool": "shell", "state": {
            "status": "completed", "input": {"command": "pytest -q"}, "output": "3 passed"}}}),
        _agent({"type": "step_finish", "part": {"reason": "stop",
                                                "tokens": {"input": 5, "output": 7}}}),
        # Stored cut short, so not JSON; the dash must survive.
        json.dumps({"type": "agent", "raw":
                    '{"type":"text","part":{"text":"a \\u2014 b and more'}),
        json.dumps({"type": "driver_done", "exit_reason": "done"}),
        "not json at all",
    ]
    feed = parse_feed(lines)
    assert [(i["kind"], i["label"]) for i in feed["items"]] == [
        ("start", "Started"), ("text", "Said"), ("tool", "Ran a command"),
        ("text", "Said"), ("end", "Finished")]
    assert feed["items"][2]["text"] == "pytest -q"
    assert feed["items"][3]["text"] == "a — b and more"
    assert feed["tokens"] == {"input": 5, "output": 7, "reasoning": 0}


def test_each_message_gets_a_plain_verdict():
    def check(worthy, review, reasons=()):
        return {"worthy": worthy, "checks_json": json.dumps({"design_review": review}),
                "reasons_json": json.dumps(list(reasons))}
    assert _verdict(None)["label"] == "Not checked"
    assert _verdict(check(0, {"detail": "no verdict"},
                          ["code not demonstrably present/runnable"]))["label"] \
        == "Not checked: no code yet"
    assert _verdict(check(1, {"passed": False, "detail": "nothing"}))["label"] \
        == "No redesign needed"
    yes = _verdict(check(1, {"passed": True, "detail": "INFILE now matters"}))
    assert (yes["kind"], yes["reason"]) == ("yes", "INFILE now matters")
    assert _verdict(check(1, {"passed": False, "detail": "no verdict"}))["kind"] == "failed"


def test_the_dashboard_shows_a_session_and_changes_nothing(app):  # noqa: F811
    _, orch, _ = app
    proposal_id = seed_proposal(orch)
    orch.store.upsert_session("s1", "p", "opencode", "unknown")
    client = TestClient(create_dashboard(orch))
    assert "Hindsight" in client.get("/").text
    listed = client.get("/api/sessions").json()["sessions"]
    assert listed and listed[0]["redesigns"] == 1
    detail = client.get(f"/api/sessions/{listed[0]['id']}").json()
    workers = detail["redesigns"][0]["workers"]
    assert workers and workers[0]["status"]["label"]
    ex_id = orch.store.get_proposal(proposal_id)["exploration_id"]
    worker = client.get(f"/api/workers/{ex_id}").json()
    assert worker["summary"] == "moved counts to a shared store"
    assert client.get("/api/workers/nope").status_code == 404
    assert client.get("/api/sessions/nope").status_code == 404
    # Nothing that changes state: every route is a GET.
    for route in create_dashboard(orch).routes:
        assert getattr(route, "methods", {"GET"}) <= {"GET", "HEAD"}
