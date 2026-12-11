"""A read-only page for watching what Hindsight is doing.

For each OpenCode session: every user message and what Hindsight decided about it, each
redesign it started (which message started it, why, how far along it is, whether the
design reached the agent), and, for any background worker, what it is doing now.

It is a separate app on its own port, with no route that changes anything. For a
coordinator in a Sail box, keep it on the box's localhost and reach it over SSH
(`sail box ssh enable`, then `ssh -L`): an exposed Sail port is public unless it has an
allowlist, and Sail adds no login to it.

Everything a person reads is worded here, in one place (the labels below), so the page
itself only lays things out.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Optional

from .quiet import ACTIVE_RUN_STATES, EXPLORATION_WORK_STATES, why_not_quiet

_FEED_LINES = 600
_TEXT_CHARS = 1500
_PAGE = Path(__file__).parent / "dashboard_page.html"
# The final worker builds the delivered design from what the others found.
_FINAL = "council_synthesis"

# ------------------------------------------------------------------ wording

# (label, tone); tone is one of live, good, bad, quiet.
RUN_STATUS = {
    "NEW": ("Starting", "live"),
    "PLANNED": ("Planning approaches", "live"),
    "LAUNCHED": ("Exploring approaches", "live"),
    "SELECTING": ("Building the final design", "live"),
    "READY_TO_DELIVER": ("Ready, waiting for the agent to pause", "live"),
    "DELIVERED": ("Delivered to the agent", "good"),
    "ALL_FAILED": ("Failed: no approach finished", "bad"),
    "NONE_QUALIFIED": ("Stopped: no approach was good enough", "bad"),
    "BUDGET_REFUSED": ("Stopped by the budget", "bad"),
    "DROPPED_STALE": ("Dropped: the project moved on", "quiet"),
}

WORKER_STATUS = {
    "PENDING": ("Waiting to start", "live"),
    "PROVISIONING": ("Starting its box", "live"),
    "RUNNING": ("Working", "live"),
    "TESTING": ("Running tests", "live"),
    "GATING": ("Checking its result", "live"),
    "NUDGE_READY": ("Ready to deliver", "live"),
    "SHOWN": ("Delivered", "good"),
    "ADOPTED": ("Applied by the agent", "good"),
    "INBOX": ("Saved for later", "quiet"),
    "DISMISSED": ("Dismissed", "quiet"),
    "EXPIRED": ("Expired", "quiet"),
    "CANCELLED": ("Cancelled", "quiet"),
    "SUPERSEDED": ("Replaced by a newer design", "quiet"),
    "FAILED": ("Failed", "bad"),
}

# What a run step means, for the redesign's timeline.
RUN_STEP = {
    "PLANNED": "Review asked for a redesign",
    "LAUNCHED": "Approaches started",
    "SELECTING": "Approaches finished; final design started",
    "READY_TO_DELIVER": "Final design finished",
    "DELIVERED": "Delivered to the agent",
    "ALL_FAILED": "Every approach failed",
    "NONE_QUALIFIED": "No approach was good enough",
    "BUDGET_REFUSED": "Stopped by the budget",
    "DROPPED_STALE": "Dropped: the project moved on",
}

# Why a message wasn't reviewed (session_gate reasons).
SKIP_REASONS = (
    ("code not", "Not checked: no code yet"),
    ("background run is ongoing", "Not checked: a redesign was already running"),
    ("as many runs as it may", "Not checked: this session's redesign limit is reached"),
    ("too few turns", "Not checked: too soon after the last redesign"),
)

TOOL_VERBS = {
    "shell": "Ran a command", "bash": "Ran a command", "read": "Read a file",
    "write": "Wrote a file", "edit": "Edited a file", "patch": "Edited files",
    "glob": "Looked for files", "grep": "Searched the code", "list": "Listed a folder",
    "todowrite": "Updated its to-do list", "todoread": "Read its to-do list",
    "webfetch": "Fetched a web page", "task": "Started a helper",
}


def _status(table: dict, state: str) -> dict:
    label, tone = table.get(state, (state.replace("_", " ").capitalize(), "quiet"))
    return {"state": state, "label": label, "tone": tone}


# ------------------------------------------------------------------ helpers


def _cut(text, n: int = _TEXT_CHARS) -> str:
    text = str(text or "").strip()
    return text if len(text) <= n else text[:n].rstrip() + " …"


def _decode_json_string(body: str) -> str:
    """The inside of a JSON string literal that may have been cut short."""
    for trim in range(0, 7):
        try:
            return json.loads('"' + body[:len(body) - trim] + '"')
        except ValueError:
            continue
    return body


def _no_header(text: str) -> str:
    return re.sub(r"^\s*#+\s*RATIONALE\s*", "", text or "")


def _direction(budget_json: str | None) -> tuple[str, str]:
    """An approach's name and what it tries, from the brief the planner gave it."""
    try:
        text = (json.loads(budget_json or "{}") or {}).get("direction") or ""
    except ValueError:
        text = ""
    if not text:
        return "", ""
    name, _, rest = text.partition(":")
    if rest and len(name) <= 90:
        return name.strip(), rest.strip()
    return _cut(text, 80), text


def _approach_name(strategy: str, index: int, budget_json: str | None) -> tuple[str, str]:
    if strategy == _FINAL:
        return "Final design", ("Combines what the approaches found, following the plan "
                                "the council chose")
    name, about = _direction(budget_json)
    if name:
        return name, about
    if strategy == "open_redesign":
        return "Open-ended redesign", "Redesigns freely, without a set direction"
    return f"Approach {index}", ""


def _minutes(start, end, live: bool = True) -> Optional[float]:
    """How long it took, or has taken so far; None when it stopped without a finish
    time (a delivered final worker keeps its box but isn't working)."""
    if not start or (end is None and not live):
        return None
    return round(((end or time.time()) - start) / 60, 1)


def _finished(exit_reason) -> bool:
    return (exit_reason or "done") == "done"


# ------------------------------------------------------------------ the feed


def _from_cut_line(raw: str) -> Optional[dict]:
    """A long event was stored cut short, so it isn't JSON; keep what can be read."""
    kind = re.search(r'"type":\s*"([a-z_]+)"', raw)
    if not kind:
        return None
    tool = re.search(r'"tool":\s*"([^"]+)"', raw)
    text = re.search(r'"(?:text|command|filePath|path)":\s*"((?:[^"\\]|\\.)*)', raw)
    detail = _decode_json_string(text.group(1)) if text else ""
    k = kind.group(1)
    if k == "tool_use":
        name = tool.group(1) if tool else ""
        return {"kind": "tool", "label": TOOL_VERBS.get(name, f"Used {name}"),
                "text": _cut(detail, 600), "cut": True}
    if k in ("text", "reasoning"):
        return {"kind": k, "label": "Said" if k == "text" else "Thinking",
                "text": _cut(detail), "cut": True}
    return None


def _tool_detail(inp: dict) -> str:
    for key in ("command", "filePath", "path", "pattern", "url", "query", "description"):
        if inp.get(key):
            return str(inp[key])
    return json.dumps(inp)[:300] if inp else ""


def parse_feed(lines: list[str]) -> dict:
    """The worker driver's events.jsonl as steps a person can follow: what the worker
    said, each tool call, when it started and finished. Token counts are totalled
    rather than listed."""
    items: list[dict] = []
    tokens = {"input": 0, "output": 0, "reasoning": 0}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except ValueError:
            continue
        kind = evt.get("type")
        if kind == "harness_start":
            items.append({"kind": "start", "label": "Started",
                          "text": f"model {evt.get('model', '')}".strip(), "ts": evt.get("ts")})
            continue
        if kind == "driver_done":
            reason = evt.get("exit_reason") or ""
            items.append({"kind": "end", "label": "Finished",
                          "text": "" if reason == "done" else reason, "ts": evt.get("ts")})
            continue
        if kind != "agent":
            continue
        raw = str(evt.get("raw") or "")
        try:
            data = json.loads(raw)
        except ValueError:
            item = _from_cut_line(raw)
            if item:
                items.append(item)
            continue
        dtype = data.get("type") or ""
        part = data.get("part") or {}
        ts = (data.get("timestamp") or 0) / 1000 or None
        if dtype == "text" and (part.get("text") or "").strip():
            items.append({"kind": "text", "label": "Said", "text": _cut(part["text"]), "ts": ts})
        elif dtype == "reasoning" and (part.get("text") or "").strip():
            items.append({"kind": "reasoning", "label": "Thinking",
                          "text": _cut(part["text"]), "ts": ts})
        elif dtype == "tool_use":
            state = part.get("state") or {}
            name = part.get("tool") or ""
            items.append({"kind": "tool", "label": TOOL_VERBS.get(name, f"Used {name}"),
                          "text": _cut(_tool_detail(state.get("input") or {}), 600),
                          "output": _cut(state.get("output") or "", 1200),
                          "failed": state.get("status") == "error", "ts": ts})
        elif dtype == "step_finish":
            for k in tokens:
                tokens[k] += int((part.get("tokens") or {}).get(k) or 0)
        elif dtype == "error":
            items.append({"kind": "error", "label": "Error",
                          "text": _cut(json.dumps(data.get("error"))), "ts": ts})
    return {"items": items, "tokens": tokens}


# ------------------------------------------------------------------ OpenCode


def opencode_sessions() -> dict:
    """Sessions OpenCode itself has open, when told where its server is
    (HINDSIGHT_OPENCODE_URL, and HINDSIGHT_OPENCODE_PASSWORD if it has one)."""
    url = os.environ.get("HINDSIGHT_OPENCODE_URL")
    if not url:
        return {"connected": False, "error": "", "sessions": {}}
    import httpx
    auth = None
    if os.environ.get("HINDSIGHT_OPENCODE_PASSWORD"):
        auth = ("opencode", os.environ["HINDSIGHT_OPENCODE_PASSWORD"])
    try:
        rows = httpx.get(f"{url.rstrip('/')}/api/session", auth=auth, timeout=5).json()
    except Exception as e:  # noqa: BLE001 - the page says so instead
        return {"connected": False, "error": f"Couldn't reach OpenCode at {url}: "
                f"{str(e)[:120]}", "sessions": {}}
    out = {}
    for row in rows.get("data") or []:
        t = row.get("time") or {}
        out[row.get("id")] = {
            "directory": ((row.get("location") or {}).get("directory")
                          or row.get("directory") or ""),
            "title": row.get("title") or "",
            "busy": (t.get("busy") or 0) > (t.get("idle") or 0),
            "updated": (t.get("updated") or 0) / 1000 or None,
        }
    return {"connected": True, "error": "", "sessions": out}


def _agent_state(oc: dict, row: Optional[dict]) -> str:
    if row:
        return "working" if row["busy"] else "idle"
    return "closed" if oc["connected"] else ""


# ------------------------------------------------------------------ the data


def _user_messages(store, session_id: str) -> list[dict]:
    rows = store._query(
        "SELECT m.raw_blob, m.ts, m.turn_id, t.n FROM messages m "
        "LEFT JOIN turns t ON m.turn_id=t.id "
        "WHERE m.session_id=? AND m.role='user' ORDER BY m.ts", (session_id,))
    out = []
    for r in rows:
        raw = store._blob_get(r["raw_blob"]) if r["raw_blob"] else ""
        try:
            text = json.loads(raw).get("text") if raw and raw.startswith("{") else raw
        except ValueError:
            text = raw
        out.append({"n": r["n"], "turn_id": r["turn_id"], "ts": r["ts"],
                    "text": str(text or "")})
    return out


def _checks_by_turn(store, session_id: str) -> dict:
    out: dict = {}
    for c in store._query("SELECT * FROM session_checks WHERE session_id=? ORDER BY ts",
                          (session_id,)):
        out[c["turn_id"]] = c  # the latest check of a turn wins
    return out


def _verdict(check) -> dict:
    """What Hindsight decided about one message, in words."""
    if check is None:
        return {"kind": "none", "label": "Not checked", "reason": ""}
    try:
        checks = json.loads(check["checks_json"] or "{}")
        reasons = json.loads(check["reasons_json"] or "[]")
    except ValueError:
        checks, reasons = {}, []
    review = checks.get("design_review") or {}
    detail = str(review.get("detail") or "")
    if not check["worthy"]:
        joined = " ".join(reasons)
        for needle, label in SKIP_REASONS:
            if needle in joined:
                return {"kind": "skipped", "label": label, "reason": ""}
        return {"kind": "skipped", "label": "Not checked", "reason": joined}
    if review.get("passed"):
        return {"kind": "yes", "label": "Asked for a redesign", "reason": detail}
    if detail in ("", "no verdict"):
        return {"kind": "failed", "label": "Review didn't finish",
                "reason": "The review call failed, so this message wasn't judged."}
    return {"kind": "no", "label": "No redesign needed",
            "reason": "" if detail.lower() in ("nothing", "none") else detail}


def _title(oc: Optional[dict], messages: list[dict], session_id: str) -> str:
    if oc and oc.get("title"):
        return oc["title"]
    if messages:
        first = " ".join(messages[0]["text"].split())
        return _cut(first, 70) or session_id
    return session_id


def _session_badge(runs: list) -> dict:
    if not runs:
        return {"label": "Watching", "tone": "quiet"}
    states = [r["state"] for r in runs]
    if any(s in ACTIVE_RUN_STATES for s in states):
        return {"label": "Redesign in progress", "tone": "live"}
    last = states[-1]
    if last == "READY_TO_DELIVER":
        return {"label": "Design ready", "tone": "live"}
    if last == "DELIVERED":
        return {"label": "Redesign delivered", "tone": "good"}
    label, tone = RUN_STATUS.get(last, (last, "quiet"))
    return {"label": label, "tone": tone}


def _real(path) -> str:
    try:
        return os.path.realpath(str(path)) if path else ""
    except (OSError, ValueError):
        return ""


def sessions(orch) -> dict:
    """The session list: every session Hindsight has seen, plus any open in OpenCode."""
    store = orch.store
    oc = opencode_sessions()
    seen = []
    ids = set()
    for s in store._query("SELECT * FROM sessions ORDER BY started_at DESC LIMIT 100"):
        sid = s["id"]
        ids.add(sid)
        messages = _user_messages(store, sid)
        runs = store._query("SELECT state FROM runs WHERE session_id=? ORDER BY created_at",
                            (sid,))
        oc_row = oc["sessions"].get(sid)
        seen.append({
            "id": sid, "title": _title(oc_row, messages, sid),
            "agent": _agent_state(oc, oc_row),
            "last_activity": store.last_activity_ts(sid),
            "messages": len(messages), "redesigns": len(runs),
            "badge": _session_badge(runs), "seen_by_hindsight": True,
        })
    here = _real(getattr(getattr(orch, "cfg", None), "project_dir", None))
    for sid, row in oc["sessions"].items():
        if sid in ids:
            continue
        # OpenCode lists every session it remembers, from every folder. Show only this
        # project's, and not empty ones it never named.
        if here and _real(row.get("directory")) != here:
            continue
        if not row["title"]:
            continue
        seen.append({"id": sid, "title": row["title"] or sid,
                     "agent": _agent_state(oc, row),
                     "last_activity": row["updated"], "messages": 0, "redesigns": 0,
                     "badge": {"label": "Not seen by Hindsight", "tone": "quiet"},
                     "seen_by_hindsight": False})
    seen.sort(key=lambda r: r["last_activity"] or 0, reverse=True)
    return {"now": time.time(), "opencode": {"connected": oc["connected"],
                                             "error": oc["error"]},
            "sessions": seen}


def _delivery(store, proposal_id: str | None) -> dict:
    if not proposal_id:
        return {}
    row = store._query_one(
        "SELECT shown_at, agent_sent_at FROM nudges WHERE proposal_id=? "
        "ORDER BY shown_at LIMIT 1", (proposal_id,))
    if row is None:
        return {}
    return {"shown_at": row["shown_at"], "agent_sent_at": row["agent_sent_at"]}


def _summary_of(store, exploration_id: str) -> str:
    proposal = store._query_one("SELECT id FROM proposals WHERE exploration_id=?",
                                (exploration_id,))
    if proposal is None:
        return ""
    found = (store.get_proposal(proposal["id"]) or {}).get("summary")
    return str(found.get("summary") or "") if isinstance(found, dict) else str(found or "")


def _worker_status(e) -> dict:
    if e["state"] == "DISCARDED":
        # The approaches end here once the final design has used them.
        return ({"state": "DISCARDED", "label": "Finished", "tone": "quiet"}
                if _finished(e["exit_reason"]) else
                {"state": "DISCARDED", "label": "Stopped", "tone": "bad"})
    return _status(WORKER_STATUS, e["state"])


def _turn_of(run, started: dict) -> Optional[int]:
    if run["id"] in started:
        return started[run["id"]]
    try:
        label = (json.loads(run["target_requirement_ids_json"] or "[]") or [""])[0]
        return int(label[1:]) if label.startswith("T") and label[1:].isdigit() else None
    except (ValueError, IndexError, TypeError):
        return None


def session_detail(orch, session_id: str) -> Optional[dict]:
    store = orch.store
    known = store._query_one("SELECT * FROM sessions WHERE id=?", (session_id,))
    oc = opencode_sessions()
    oc_row = oc["sessions"].get(session_id)
    if known is None and oc_row is None:
        return None
    messages = _user_messages(store, session_id) if known else []
    checks = _checks_by_turn(store, session_id) if known else {}
    number_of_turn = {m["n"]: i for i, m in enumerate(messages, start=1)
                      if m["n"] is not None}

    redesigns = []
    rows = store._query("SELECT * FROM runs WHERE session_id=? ORDER BY created_at",
                        (session_id,)) if known else []
    started = {r["id"]: r["turn_n"] for r in store.runs_started(session_id)} if known else {}
    for i, r in enumerate(rows, start=1):
        turn_n = _turn_of(r, started)
        trigger = next((m for m in messages if m["n"] == turn_n), None)
        reason = ""
        if trigger is not None:
            v = _verdict(checks.get(trigger["turn_id"]))
            reason = v["reason"] if v["kind"] == "yes" else ""
        workers = []
        approaches = 0
        for e in store._query("SELECT * FROM explorations WHERE run_id=? ORDER BY created_at",
                              (r["id"],)):
            if e["strategy"] != _FINAL:
                approaches += 1
            name, about = _approach_name(e["strategy"], approaches, e["budget_json"])
            workers.append({
                "id": e["id"], "final": e["strategy"] == _FINAL, "name": name,
                "about": _cut(about, 400), "status": _worker_status(e),
                "live": e["state"] in EXPLORATION_WORK_STATES and bool(e["box_id"]),
                "minutes": _minutes(e["created_at"], e["finished_at"],
                                    e["state"] in EXPLORATION_WORK_STATES),
                "problem": "" if _finished(e["exit_reason"]) else _cut(e["exit_reason"], 300),
            })
        chairman = {}
        try:
            chairman = json.loads(r["chairman_json"] or "{}") or {}
        except ValueError:
            pass
        steps = [{"label": RUN_STEP[ev["to_state"]], "ts": ev["ts"]}
                 for ev in store._query("SELECT to_state, ts FROM run_events WHERE run_id=? "
                                        "ORDER BY ts", (r["id"],))
                 if ev["to_state"] in RUN_STEP]
        delivery = _delivery(store, r["winner_proposal_id"])
        if delivery.get("agent_sent_at"):
            steps.append({"label": "The agent received it in its session",
                          "ts": delivery["agent_sent_at"]})
        final = next((w for w in workers if w["final"]), None)
        redesigns.append({
            "id": r["id"], "number": i, "status": _status(RUN_STATUS, r["state"]),
            "started_at": r["created_at"], "finished_at": r["finished_at"],
            "after_message": number_of_turn.get(turn_n), "reason": reason,
            "steps": steps, "workers": workers, "delivery": delivery,
            "design_id": r["winner_proposal_id"] or "",
            "design_summary": _cut(_summary_of(store, final["id"]), 3000) if final else "",
            "council": _cut(_no_header(chairman.get("rationale") or ""), 4000),
            "plan": _cut(chairman.get("directive") or "", 4000),
        })

    run_after = {d["after_message"]: d["number"] for d in redesigns if d["after_message"]}
    msgs = []
    for i, m in enumerate(messages, start=1):
        v = _verdict(checks.get(m["turn_id"]))
        if v["kind"] == "yes" and i in run_after:
            v = {**v, "label": f"Started redesign {run_after[i]}"}
        msgs.append({"number": i, "ts": m["ts"], "text": _cut(m["text"], 4000),
                     "verdict": v})
    return {
        "id": session_id, "title": _title(oc_row, messages, session_id),
        "agent": _agent_state(oc, oc_row),
        "seen_by_hindsight": known is not None,
        "activity": why_not_quiet(orch, session_id) if known else "",
        "messages": msgs, "redesigns": list(reversed(redesigns)),
    }


def _thinking(orch, e, live: bool) -> list[dict]:
    """The worker's reasoning: live from its box, which saves it every half minute, or
    from the session kept when it finished. OpenCode's event stream leaves it out."""
    from hindsight.box.driver import thinking_from_session
    if live:
        try:
            r = orch.sail.run(e["box_id"], ["tail", "-n", str(_FEED_LINES),
                                            "/work/thinking.jsonl"], timeout=30)
        except Exception:  # noqa: BLE001 - the view is optional
            return []
        out = []
        for line in (r.stdout or "").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and item.get("text"):
                out.append(item)
        return out
    try:
        blob = orch.store.worker_session(e["id"])
    except Exception:  # noqa: BLE001
        return []
    if isinstance(blob, bytes):
        blob = blob.decode(errors="replace")
    return thinking_from_session(blob or "")


def _with_thinking(items: list[dict], thinking: list[dict]) -> list[dict]:
    """Merge reasoning into the feed in time order. Feed items without a time keep their
    place after the item before them."""
    if not thinking:
        return items
    keyed, last = [], 0.0
    for i, item in enumerate(items):
        last = item.get("ts") or last
        keyed.append((last, 1, i, item))
    for j, t in enumerate(thinking):
        keyed.append((t.get("ts") or last, 0, j, {"kind": "reasoning", "label": "Thinking",
                                                    "text": _cut(t["text"]), "ts": t.get("ts")}))
    return [item for *_, item in sorted(keyed, key=lambda k: k[:3])]


def worker(orch, exploration_id: str) -> Optional[dict]:
    store = orch.store
    e = store.get_exploration(exploration_id)
    if e is None:
        return None
    live = e["state"] in EXPLORATION_WORK_STATES and bool(e["box_id"])
    lines: list[str] = []
    source = "Nothing recorded yet"
    error = ""
    if live:
        # A fixed command on a box the database names; nothing from the request
        # reaches the shell.
        try:
            r = orch.sail.run(e["box_id"], ["tail", "-n", str(_FEED_LINES),
                                            "/work/events.jsonl"], timeout=30)
            lines = (r.stdout or "").splitlines()
            source = "Live from its box"
        except Exception as ex:  # noqa: BLE001
            error = f"Couldn't read its box: {str(ex)[:200]}"
    if not lines:
        stored = store.worker_transcript(exploration_id)
        if stored:
            lines = stored.splitlines()[-_FEED_LINES:]
            source = "Saved when it finished"
    index = 0
    if e["run_id"] and e["strategy"] != _FINAL:
        for other in store._query("SELECT id, strategy FROM explorations WHERE run_id=? "
                                  "ORDER BY created_at", (e["run_id"],)):
            if other["strategy"] != _FINAL:
                index += 1
            if other["id"] == exploration_id:
                break
    name, about = _approach_name(e["strategy"], index, e["budget_json"])
    feed = parse_feed(lines)
    feed["items"] = _with_thinking(feed["items"], _thinking(orch, e, live))
    return {
        "id": e["id"], "name": name, "about": about, "final": e["strategy"] == _FINAL,
        "status": _worker_status(e), "live": live, "box_id": e["box_id"] or "",
        "minutes": _minutes(e["created_at"], e["finished_at"], live),
        "problem": "" if _finished(e["exit_reason"]) else str(e["exit_reason"]),
        "source": source, "error": error,
        "summary": _cut(_summary_of(store, exploration_id), 3000),
        "feed": feed["items"], "tokens": feed["tokens"],
    }


# ------------------------------------------------------------------- the app


def create_dashboard(orch):
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import HTMLResponse

    app = FastAPI(title="Hindsight dashboard", docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.get("/", response_class=HTMLResponse)
    def page():
        return _PAGE.read_text(encoding="utf-8")

    @app.get("/api/sessions")
    def api_sessions():
        return sessions(orch)

    @app.get("/api/sessions/{session_id}")
    def api_session(session_id: str):
        out = session_detail(orch, session_id)
        if out is None:
            raise HTTPException(404, "unknown session")
        return out

    @app.get("/api/workers/{exploration_id}")
    def api_worker(exploration_id: str):
        out = worker(orch, exploration_id)
        if out is None:
            raise HTTPException(404, "unknown worker")
        return out

    return app
