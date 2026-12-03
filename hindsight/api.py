"""Local HTTP API: the plugin and CLI talk to this."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .orchestrator import Orchestrator
from .sources.base import SessionEvent
import json
import time
from pathlib import Path

# Module level (not inside create_app): with `from __future__ import
# annotations`, FastAPI resolves parameter types via typing.get_type_hints,
# which cannot see closure locals — a model defined inside create_app would
# silently fail body parsing (req stays None).
class ExploreReq(BaseModel):
    session_id: str
    strategies: list[str] | None = None


class AskReq(BaseModel):
    question: str | None = None


class NudgeAckReq(BaseModel):
    displayed: bool = True


class DebugGuiReq(BaseModel):
    lines: list[str] = []


def create_app(orch: Orchestrator) -> FastAPI:
    app = FastAPI(title="hindsight", version="0.1.0")
    app.state.orch = orch
    # The desktop-app window fetches nudges cross-origin (its origin is
    # the window's own scheme/host, not 127.0.0.1:8787), so CORS must be
    # permissive or every GUI-part request fails silently.
    from fastapi.middleware.cors import CORSMiddleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.post("/events")
    def events(event: SessionEvent):
        # Every OpenCode project with the plugin sends here, so take only this project's.
        # Old plugin copies send no folder at all.
        if not _same_folder(event.project, orch.cfg.project_dir):
            return {"action": "ignored_other_project"}
        decision = orch.handle_event(event)
        return {"action": decision.action}

    @app.get("/status")
    def status():
        return orch.status()

    @app.get("/sessions/{session_id}/quiet")
    def session_quiet(session_id: str):
        """Whether the session's background work has stopped. An evaluation that
        runs outside this process waits on it between requests."""
        from . import quiet
        orch.flush(timeout=5.0)
        why = quiet.why_not_quiet(orch, session_id)
        return {"quiet": not why, "why": why}

    @app.get("/sessions/{session_id}/deliveries")
    def session_deliveries(session_id: str):
        """Every design released to the session and when the agent got it."""
        rows = orch.store._query(
            "SELECT n.id, n.proposal_id, n.shown_at, n.agent_sent_at "
            "FROM nudges n JOIN proposals p ON n.proposal_id = p.id "
            "JOIN explorations e ON p.exploration_id = e.id "
            "WHERE e.session_id=? AND n.shown_at IS NOT NULL ORDER BY n.shown_at",
            (session_id,))
        return {"deliveries": [dict(r) for r in rows]}

    @app.post("/explorations")
    def explore(req: ExploreReq):
        ids = orch.explore_now(req.session_id, req.strategies)
        if not ids:
            raise HTTPException(409, "no explorations launched (budget, no base snapshot, or no plans)")
        return {"exploration_ids": ids}

    @app.get("/explorations")
    def explorations():
        rows = orch.store.live_explorations()
        return [{"id": r["id"], "strategy": r["strategy"], "state": r["state"],
                 "box_id": r["box_id"], "created_at": r["created_at"]} for r in rows]

    @app.get("/inbox")
    def inbox():
        return orch.store.proposals_in_states(["INBOX", "NUDGE_READY", "SHOWN"])

    @app.get("/nudges/pending")
    def nudges_pending():
        """Released-but-undisplayed nudges, for the plugin's toast poll
       . Read-only; the ack endpoint records the display attempt."""
        rows = orch.store.pending_toast_nudges()
        return [{"id": r["id"], "proposal_id": r["proposal_id"],
                 "session_id": r["session_id"], "tier": r["tier"],
                 "text": r["text"], "released_at": r["shown_at"]}
                for r in rows]

    @app.post("/nudges/{nudge_id}/ack")
    def nudge_ack(nudge_id: str, req: NudgeAckReq | None = None):
        displayed = req.displayed if req is not None else True
        if not orch.store.mark_nudge_acked(nudge_id, displayed=displayed):
            raise HTTPException(404, "unknown or already-acked nudge")
        return {"ok": True}

    @app.get("/deliveries/pending")
    def deliveries_pending(session_id: str):
        """Designs for the plugin to hand to this session's main agent."""
        return orch.designs_for_agent(session_id)

    @app.post("/deliveries/{nudge_id}/sent")
    def delivery_sent(nudge_id: str):
        if not orch.store.mark_agent_delivery_sent(nudge_id):
            raise HTTPException(404, "unknown or already-sent delivery")
        return {"ok": True}

    @app.post("/debug/gui")
    def debug_gui(req: DebugGuiReq):
        """Debug sink for the GUI plugin part: the desktop-app window has
        no filesystem or `process`, so the GUI part posts its log lines
        here and they land in ~/.hindsight/gui-plugin.log."""
        p = Path.home() / ".hindsight" / "gui-plugin.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with p.open("a") as f:
            for line in req.lines[:20]:
                f.write(f"{stamp} {line[:500]}\n")
        return {"ok": True}

    @app.get("/proposals/{proposal_id}")
    def proposal(proposal_id: str):
        p = orch.store.get_proposal(proposal_id)
        if p is None:
            raise HTTPException(404, "unknown proposal")
        return p

    @app.post("/proposals/{proposal_id}/dismiss")
    def dismiss(proposal_id: str, reason: str = ""):
        p = orch.store.get_proposal(proposal_id)
        if p is None:
            raise HTTPException(404, "unknown proposal")
        orch.store.record_user_action(proposal_id, "dismiss", reason, via="api")
        # Dismissal memory: the fingerprint blocks
        # re-delivery of the same direction in this session.
        orch.delivery.record_dismissal(proposal_id, reason or "unspecified")
        orch.resume.release_proposal(proposal_id)
        return {"ok": True}

    @app.post("/proposals/{proposal_id}/ask")
    def ask(proposal_id: str, req: AskReq | None = None):
        """`hindsight_ask`: read-only facts, or a deeper question answered
        by the winning worker (this can take minutes — the box wakes and runs
        one agent turn)."""
        p = orch.store.get_proposal(proposal_id)
        if p is None:
            raise HTTPException(404, "unknown proposal")
        return orch.ask(proposal_id, (req.question if req else None))

    @app.post("/designs/{design_id}/ask")
    def design_ask(design_id: str, req: AskReq | None = None):
        """`hindsight_ask`: returns at once; the final worker's answer arrives on the
        stream as an answer event, which the plugin sends into the session."""
        if orch.store.get_proposal(design_id) is None:
            raise HTTPException(404, "unknown design")
        question = (req.question if req else None) or ""
        if not question.strip():
            raise HTTPException(400, "a question is required")
        return orch.ask_later(design_id, question)

    @app.get("/stream")
    def stream():
        """Step 16: one open stream. Unsent deliveries first, then events as they
        happen. Server-sent events, one JSON object per data line."""
        from fastapi.responses import StreamingResponse

        def gen():
            q = orch.bus.subscribe()
            try:
                for event in orch.stream_backlog():
                    yield f"data: {json.dumps(event)}\n\n"
                for event in orch.bus.listen(q):
                    yield (": keepalive\n\n" if event is None
                           else f"data: {json.dumps(event)}\n\n")
            finally:
                orch.bus.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/budget")
    def budget():
        import time as _t
        day_spend = orch.store.spend_since(_t.time() - 24 * 3600)
        return {"spend_24h_usd": round(day_spend, 4),
                "per_day_usd": orch.cfg.budget.per_day_usd,
                "per_session_usd": orch.cfg.budget.per_session_usd}

    return app


def _same_folder(sent, project_dir) -> bool:
    import os
    return bool(sent) and os.path.realpath(sent) == os.path.realpath(str(project_dir))
