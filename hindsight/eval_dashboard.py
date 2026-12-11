"""The dashboard for an evaluation run: every task in one page.

An eval runs one Hindsight coordinator per task, each with its own database under
<out>/hs/<task>/. This serves the same page as `hindsight up`, with one row per task
instead of per OpenCode session, and adds how far each task's agent has got, round
by round, beside the same task run without Hindsight when that run is given.

It only reads: the result files the eval writes after each round, and each task's
Hindsight database. Run it on your own machine:

    uv run python -m hindsight.eval_dashboard --hs-out <hindsight run's --out> \\
        --alone-out <the alone run's --out> --port 8790
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

from hindsight import dashboard as D

PLAN_FILE = "eval_plan.json"


def _read_json(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


class EvalRun:
    """One eval's output folder (and optionally the matching alone run's)."""

    def __init__(self, hs_out: Path, alone_out: Optional[Path] = None, sail=None,
                 once_out: Optional[Path] = None):
        self.hs_out = Path(hs_out)
        self.alone_out = Path(alone_out) if alone_out else None
        # The ceiling check: every round's request in one turn, without Hindsight.
        self.once_out = Path(once_out) if once_out else None
        self.sail = sail
        self._stores: dict[str, object] = {}

    # ------------------------------------------------------------ the files

    def plan(self) -> dict:
        return _read_json(self.hs_out / PLAN_FILE) or {}

    def task_names(self) -> list[str]:
        names = list(self.plan().get("tasks") or [])
        for p in sorted(self.hs_out.glob("*.json")):
            if p.name != PLAN_FILE and p.stem not in names:
                names.append(p.stem)
        hs = self.hs_out / "hs"
        if hs.is_dir():
            for d in sorted(hs.iterdir()):
                if d.is_dir() and d.name not in names:
                    names.append(d.name)
        return names

    def _base(self, alone) -> Optional[Path]:
        return {False: self.hs_out, True: self.alone_out, "once": self.once_out}[alone]

    def result(self, task: str, alone=False) -> Optional[dict]:
        base = self._base(alone)
        return _read_json(base / f"{task}.json") if base else None

    def store(self, task: str):
        if task in self._stores:
            return self._stores[task]
        db = self.hs_out / "hs" / task / "events.sqlite3"
        if not db.exists():
            return None
        from hindsight.store import Store
        self._stores[task] = Store(db)
        return self._stores[task]

    def orch(self, task: str):
        store = self.store(task)
        if store is None:
            return None
        return SimpleNamespace(store=store, sail=self.sail, reviews_open=lambda: 0)

    def session_of(self, task: str) -> Optional[str]:
        store = self.store(task)
        if store is None:
            return None
        row = store._query_one("SELECT id FROM sessions ORDER BY started_at DESC LIMIT 1")
        return row["id"] if row else None

    # ------------------------------------------------------------ progress

    def progress(self, task: str, alone=False) -> dict:
        """How far the agent has got: rounds done, passed, and whether it's still going."""
        total = (self.plan().get("rounds") or {}).get(task)
        r = self.result(task, alone)
        if r is None:
            base = self._base(alone)
            # The eval makes raw/<task> when the task's box starts.
            began = base is not None and ((base / "raw" / task).exists()
                                          or (base / "hs" / task).exists())
            return {"state": "running" if began else "waiting", "done": 0,
                    "total": total, "passed": 0, "rounds": [], "error": ""}
        s = r.get("summary") or {}
        total = s.get("rounds_total") or total
        rounds = [{"round": x.get("round"), "passed": bool(x.get("passed")),
                   "cases_passed": x.get("cases_passed"), "cases_total": x.get("cases_total"),
                   "minutes": round((x.get("agent_seconds") or 0) / 60, 1),
                   "erosion": (x.get("slopcode") or {}).get("erosion"),
                   "verbosity": (x.get("slopcode") or {}).get("verbosity")}
                  for x in r.get("rounds") or []]
        finished = "wall_seconds" in r
        error = str(r.get("error") or "").strip(" |")
        state = ("failed" if error and len(rounds) < (total or 0) else
                 "finished" if finished else "running")
        return {"state": state, "done": len(rounds), "total": total,
                "passed": sum(x["passed"] for x in rounds), "rounds": rounds,
                "error": D._cut(error, 300)}

    # ------------------------------------------------------------ the API

    def overview(self) -> dict:
        tasks = self.task_names()
        plan = self.plan()
        counts = {k: {"finished": 0, "running": 0, "failed": 0, "waiting": 0}
                  for k in ("hs", "alone", "once")}
        live_runs = workers = 0
        for t in tasks:
            counts["hs"][self.progress(t)["state"]] += 1
            if self.alone_out:
                counts["alone"][self.progress(t, alone=True)["state"]] += 1
            if self.once_out:
                counts["once"][self.progress(t, alone="once")["state"]] += 1
            store = self.store(t)
            if store is not None:
                live_runs += store._query_one(
                    "SELECT COUNT(*) n FROM runs WHERE state IN (%s)"
                    % ",".join("?" * len(D.ACTIVE_RUN_STATES)),
                    tuple(D.ACTIVE_RUN_STATES))["n"]
                workers += store._query_one(
                    "SELECT COUNT(*) n FROM explorations WHERE state IN (%s)"
                    % ",".join("?" * len(D.EXPLORATION_WORK_STATES)),
                    tuple(D.EXPLORATION_WORK_STATES))["n"]
        return {"tasks": len(tasks), "model": plan.get("model", ""),
                "workers_per_redesign": plan.get("workers_per_redesign"),
                "hindsight": counts["hs"], "alone": counts["alone"] if self.alone_out else None,
                "once": counts["once"] if self.once_out else None,
                "redesigns_running": live_runs, "workers_running": workers}

    def sessions(self) -> dict:
        rows = []
        for t in self.task_names():
            p = self.progress(t)
            # Which of the runs has this task going right now.
            live = [name for name, arm, on in (("With Hindsight", False, True),
                                                ("Alone", True, self.alone_out),
                                                ("All at once", "once", self.once_out))
                    if on and self.progress(t, alone=arm)["state"] == "running"]
            orch = self.orch(t)
            sid = self.session_of(t)
            runs = (orch.store._query("SELECT state FROM runs WHERE session_id=? "
                                      "ORDER BY created_at", (sid,)) if sid else [])
            badge = D._session_badge(runs) if sid else {"label": "Not started", "tone": "quiet"}
            if p["state"] == "failed":
                badge = {"label": "Stopped by an error", "tone": "bad"}
            last = orch.store.last_activity_ts(sid) if sid else None
            rows.append({
                "id": f"task:{t}", "title": t, "agent": "working" if live else "",
                "running_in": live,
                "last_activity": last, "messages": p["done"], "redesigns": len(runs),
                "badge": badge, "seen_by_hindsight": True,
                "progress": _progress_line(p),
                "alone": _progress_line(self.progress(t, alone=True)) if self.alone_out else "",
                "once": _once_line(self.progress(t, alone="once")) if self.once_out else "",
                "sort": 0 if live else {"running": 0, "failed": 1, "waiting": 2,
                                        "finished": 3}[p["state"]],
            })
        rows.sort(key=lambda r: (r["sort"], -(r["last_activity"] or 0), r["title"]))
        return {"now": time.time(), "opencode": {"connected": True, "error": ""},
                "eval": self.overview(), "sessions": rows}

    def session(self, row_id: str) -> Optional[dict]:
        if not row_id.startswith("task:"):
            return None
        task = row_id[5:]
        if task not in self.task_names():
            return None
        p = self.progress(task)
        out: dict = {"id": row_id, "title": task, "agent": "working" if p["state"] == "running" else "",
                     "seen_by_hindsight": True, "redesigns": [], "messages": [],
                     "activity": "", "progress": p,
                     "alone_progress": self.progress(task, alone=True) if self.alone_out else None,
                     "once_progress": (self.progress(task, alone="once")
                                       if self.once_out else None)}
        orch, sid = self.orch(task), self.session_of(task)
        if orch is not None and sid:
            detail = D.session_detail(orch, sid) or {}
            for key in ("redesigns", "messages", "activity"):
                out[key] = detail.get(key) or out[key]
            out["session_id"] = sid
        return out

    def worker(self, exploration_id: str) -> Optional[dict]:
        for t in self.task_names():
            orch = self.orch(t)
            if orch is not None and orch.store.get_exploration(exploration_id):
                return D.worker(orch, exploration_id)
        return None


def _once_line(p: dict) -> str:
    if p["state"] == "waiting":
        return "Not started"
    if not p["rounds"]:
        return "Building everything in one turn" if p["state"] == "running" else "Stopped by an error"
    last = p["rounds"][-1]
    return f"Done · {last['cases_passed']}/{last['cases_total']} tests"


def _progress_line(p: dict) -> str:
    total = p["total"] or "?"
    if p["state"] == "waiting":
        return "Not started"
    words = {"running": "Round {n} of {t}", "finished": "Finished {d} of {t} rounds",
             "failed": "Stopped after {d} of {t} rounds"}[p["state"]]
    if p["state"] == "running" and p["total"] and p["done"] >= p["total"]:
        # The eval waits for a last design to land before scoring the task.
        words = "All {d} rounds done · waiting for the last design"
    line = words.format(n=p["done"] + 1, d=p["done"], t=total)
    if p["rounds"]:
        last = p["rounds"][-1]
        line += f" · last round {last['cases_passed']}/{last['cases_total']} tests"
    return line


def create_eval_dashboard(run: EvalRun):
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import HTMLResponse

    app = FastAPI(title="Hindsight eval dashboard", docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.get("/", response_class=HTMLResponse)
    def page():
        return D._PAGE.read_text(encoding="utf-8")

    @app.get("/api/sessions")
    def api_sessions():
        return run.sessions()

    @app.get("/api/sessions/{row_id}")
    def api_session(row_id: str):
        out = run.session(row_id)
        if out is None:
            raise HTTPException(404, "unknown task")
        return out

    @app.get("/api/workers/{exploration_id}")
    def api_worker(exploration_id: str):
        out = run.worker(exploration_id)
        if out is None:
            raise HTTPException(404, "unknown worker")
        return out

    return app


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hs-out", required=True, type=Path,
                    help="the --out folder of the run with Hindsight")
    ap.add_argument("--alone-out", type=Path, help="the --out folder of the run without it")
    ap.add_argument("--once-out", type=Path,
                    help="the --out folder of the all-at-once run (--all-at-once)")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--host", default="127.0.0.1",
                    help="keep the default unless you mean to share it on your network")
    ap.add_argument("--no-live", action="store_true",
                    help="don't read workers' live activity from their boxes")
    args = ap.parse_args()
    sail = None
    if not args.no_live:
        from hindsight.sail_client import SailClient
        sail = SailClient()
    import uvicorn
    print(f"Eval dashboard: http://{args.host}:{args.port}", flush=True)
    uvicorn.run(create_eval_dashboard(EvalRun(args.hs_out, args.alone_out, sail,
                                              args.once_out)),
                host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
