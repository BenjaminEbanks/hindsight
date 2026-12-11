"""Whether a session's background work has stopped: nothing in flight that could still
send the agent a design. The evaluation waits on this between requests, and the
coordinator serves it at /sessions/{id}/quiet so an evaluation can wait from outside.
"""

from __future__ import annotations

ACTIVE_RUN_STATES = ("NEW", "PLANNED", "LAUNCHED", "SELECTING")
# Explorations still doing work. NUDGE_READY (awaiting the delivery decision) and
# SHOWN (awaiting the user) are resolved by a delivery decision, not by more
# background work, so they don't keep a session from being quiet.
EXPLORATION_WORK_STATES = ("PENDING", "PROVISIONING", "RUNNING", "TESTING", "GATING")


def _marks(values) -> str:
    return ",".join("?" for _ in values)


def delivery_pending(store, session_id: str) -> bool:
    """A READY_TO_DELIVER run whose winner has no delivery decision yet (shown or
    held: a held decision is final)."""
    return bool(store._query(
        "SELECT 1 FROM runs WHERE session_id=? AND state='READY_TO_DELIVER' "
        "AND winner_proposal_id IS NOT NULL AND NOT EXISTS ("
        "SELECT 1 FROM deliveries d "
        "WHERE d.proposal_id=runs.winner_proposal_id) LIMIT 1",
        (session_id,)))


def why_not_quiet(orch, session_id: str) -> str:
    """'' when quiet, else what is still going on."""
    store = orch.store
    if orch.reviews_open():
        return "a design review is running"
    if store._query(
            f"SELECT 1 FROM runs WHERE session_id=? AND state IN "
            f"({_marks(ACTIVE_RUN_STATES)}) LIMIT 1",
            (session_id, *ACTIVE_RUN_STATES)):
        return "a run is active"
    if store._query(
            f"SELECT 1 FROM explorations e LEFT JOIN runs r ON e.run_id = r.id "
            f"WHERE e.session_id=? AND e.state IN ({_marks(EXPLORATION_WORK_STATES)}) "
            f"AND (r.id IS NULL OR r.state IN ({_marks(ACTIVE_RUN_STATES)})) LIMIT 1",
            # A worker left over from a finished run can't change the result.
            (session_id, *EXPLORATION_WORK_STATES, *ACTIVE_RUN_STATES)):
        return "a worker is running"
    if delivery_pending(store, session_id):
        return "a design is waiting for its delivery decision"
    # The latest turn's chain must be complete too: the settle verdict and the
    # session check. Otherwise a wait can end while the turn handler is mid-turn,
    # and the last turn never gets a decision.
    turn = store.latest_turn(session_id)
    if turn is not None and turn["usable"] is None:
        return "the latest turn is still settling"
    if turn is not None:
        check = store.latest_session_check(session_id)
        if check is None or check["turn_id"] != turn["id"]:
            return "the latest turn hasn't been checked yet"
    return ""


def quiet(orch, session_id: str) -> bool:
    return not why_not_quiet(orch, session_id)
