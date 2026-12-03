import json

from fastapi.testclient import TestClient

from hindsight.eval_dashboard import EvalRun, create_eval_dashboard


def _result(task, rounds, total, done=False, error=""):
    r = {"task": task, "rounds": [{"round": i + 1, "passed": ok, "cases_passed": 9 if ok else 7,
                                   "cases_total": 9, "agent_seconds": 120,
                                   "slopcode": {"erosion": 0.5, "verbosity": 0.2}}
                                  for i, ok in enumerate(rounds)],
         "summary": {"rounds_total": total}, "error": error}
    if done:
        r["wall_seconds"] = 100
    return r


def test_tasks_show_progress_beside_the_alone_run(tmp_path):
    hs, alone = tmp_path / "hs-run", tmp_path / "alone-run"
    hs.mkdir(), alone.mkdir()
    (hs / "eval_plan.json").write_text(json.dumps(
        {"tasks": ["a", "b", "c"], "rounds": {"a": 3, "b": 2, "c": 4}, "model": "m",
         "workers_per_redesign": 3}))
    (hs / "a.json").write_text(json.dumps(_result("a", [True], 3)))
    (hs / "b.json").write_text(json.dumps(_result("b", [True, False], 2, done=True)))
    (alone / "a.json").write_text(json.dumps(_result("a", [True, True, True], 3, done=True)))
    (alone / "raw" / "c").mkdir(parents=True)  # started, no round finished yet
    c = TestClient(create_eval_dashboard(EvalRun(hs, alone)))
    d = c.get("/api/sessions").json()
    assert d["eval"]["hindsight"] == {"finished": 1, "running": 1, "failed": 0, "waiting": 1}
    rows = {r["title"]: r for r in d["sessions"]}
    assert rows["a"]["progress"] == "Round 2 of 3 · last round 9/9 tests"
    assert rows["a"]["alone"] == "Finished 3 of 3 rounds · last round 9/9 tests"
    assert rows["c"]["progress"] == "Not started"
    assert rows["c"]["alone"] == "Round 1 of 4"
    (hs / "a.json").write_text(json.dumps(_result("a", [True, True, True], 3)))
    row = {r["title"]: r for r in c.get("/api/sessions").json()["sessions"]}["a"]
    assert row["progress"].startswith("All 3 rounds done · waiting for the last design")
    detail = c.get("/api/sessions/task:a").json()
    assert detail["progress"]["state"] == "running" and len(detail["alone_progress"]["rounds"]) == 3
    assert c.get("/api/sessions/task:nope").status_code == 404
    assert c.get("/api/workers/x").status_code == 404
    assert {r.path for r in c.app.routes if "POST" in getattr(r, "methods", set())} == set()


def test_thinking_is_merged_into_the_feed_in_time_order():
    from hindsight import dashboard as D
    items = [{"kind": "start", "label": "Started", "ts": 10.0},
             {"kind": "tool", "label": "Ran", "ts": 30.0},
             {"kind": "end", "label": "Finished", "ts": None}]
    merged = D._with_thinking(items, [{"ts": 20.0, "text": "plan"}, {"ts": 40.0, "text": "check"}])
    assert [i["label"] for i in merged] == ["Started", "Thinking", "Ran", "Finished", "Thinking"]
    assert D._with_thinking(items, []) == items


def test_the_session_list_shows_only_this_projects_opencode_sessions(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from hindsight import dashboard as D
    here, elsewhere = tmp_path / "demo", tmp_path / "other"
    here.mkdir(), elsewhere.mkdir()
    oc = {"connected": True, "error": "", "sessions": {
        "a": {"directory": str(here), "title": "Code checker", "busy": True, "updated": 2},
        "b": {"directory": str(elsewhere), "title": "Old work", "busy": False, "updated": 3},
        "c": {"directory": str(here), "title": "", "busy": True, "updated": 1}}}
    monkeypatch.setattr(D, "opencode_sessions", lambda: oc)
    store = SimpleNamespace(_query=lambda *a, **k: [])
    orch = SimpleNamespace(store=store, cfg=SimpleNamespace(project_dir=here))
    assert [s["id"] for s in D.sessions(orch)["sessions"]] == ["a"]
