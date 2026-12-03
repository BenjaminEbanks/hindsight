"""Delivery and dismissal memory.

Timing: as soon as a design exists, mid-turn included. Messages are stored when they
arrive, so the check for unseen ones holds at any moment. The one-run-per-session
limit paces deliveries.

Recipient: the main agent, as a synthetic message, so it is never taken for a user
request. It is a pointer: two or three sentences in the final engineer's words, the
design's folder outside the project, its REPORT.md, the messages it did not see and the
tools. No diff. The agent recommends first and changes the project once the user agrees.
The desktop toast shows the summary to the user.

Dismissal memory: the design review is told what the user turned down.

A design that has fallen behind is still sent, listing what it has not seen.
late_messages="retry_final" sends it back to the worker first instead.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Callable, Optional, Sequence, TYPE_CHECKING

if TYPE_CHECKING:
    from .resume import WorkerResume
    from .selection import Selector

from .config import HindsightConfig
from .design_folder import REPORT_NAME
from .design_review import run_dismissed_key
from .store import Store, design_folder_key

log = logging.getLogger("hindsight")


def dismissal_fingerprint(target_requirement_ids: list[str], strategy: str) -> dict:
    return {
        "requirements": sorted(target_requirement_ids),
        "strategy": strategy,
    }


def _summary_assumptions(proposal: dict) -> list[str]:
    summary = proposal.get("summary")
    if not isinstance(summary, dict):
        return []
    return [a.get("assumption", str(a)) if isinstance(a, dict) else str(a)
            for a in summary.get("assumptions") or []]


_MAX_MISSED_CHARS = 400
_MAX_SUMMARY_CHARS = 900


def render_agent_message(summary: str, folder: str, design_id: str,
                         missed: Sequence[str] = (), has_tools: bool = True,
                         tests_line: str = "") -> str:
    """The delivery (step 18): a pointer, not a diff. Sent as a synthetic message, so
    it is never taken for a user request."""
    folder = folder.rstrip("/")
    parts = [
        "Hindsight, the background system, finished a redesign of this code. This is "
        "not from the user.",
        "What changed, in the final engineer's words (not verified): "
        + (summary.strip()[:_MAX_SUMMARY_CHARS] or "(it gave no summary)"),
    ]
    if tests_line:
        parts.append(tests_line)
    if folder:
        parts.append(f"The complete code is in {folder}/code, and {folder}/{REPORT_NAME} "
                     "is its report: what was built, why, what was tested and assumed.")
    else:
        parts.append("Its folder could not be written, so there is no report.")
    if missed:
        listed = "\n".join(f"- {m[:_MAX_MISSED_CHARS]}" for m in missed)
        parts.append("It was finished before these user messages, so check it against "
                     f"them:\n{listed}")
    if folder:
        parts.append(
            f"To run it, work inside {folder}/code. It has no installed dependencies "
            "(no node_modules or virtualenv), so install what it needs there, and check "
            "that imports load from that folder rather than from the project, which may "
            "be installed in this environment.")
    if has_tools:
        parts.append(
            f"Its id is {design_id}. hindsight_ask(design, question) asks the engineer who "
            "built it, who still has its whole working session; the answer is the tool's "
            "result, or arrives here later if it takes long.")
    parts.append(
        "Finish the step you are on first. Then read the report, look at the design and "
        "run it, ask when something is unclear, and use whatever improves the code: all "
        "of it, part of it, or only its ideas, written your own way. Recommend changes "
        "to the project to the user first, and make them once they agree.")
    return "\n\n".join(parts)


class DeliveryManager:
    def __init__(self, cfg: HindsightConfig, store: Store,
                 nudge_fn: Callable[[str], str]):
        self.cfg = cfg
        self.store = store
        self.nudge_fn = nudge_fn
        # Wired by the orchestrator after construction.
        self.selector: "Selector | None" = None
        self.resume: "WorkerResume | None" = None

    # -------------------------------------------------------------- public

    def maybe_deliver(self, session_id: str) -> list[dict]:
        """Attempt delivery for every READY_TO_DELIVER run of the session.
        Returns the decision log. Never raises."""
        decisions: list[dict] = []
        try:
            for run in self.store.runs_in_state(session_id, "READY_TO_DELIVER"):
                decisions.append(self._deliver_run(run, session_id))
        except Exception:  # noqa: BLE001 - delivery must never crash the caller
            log.exception("delivery attempt failed for %s", session_id)
        return decisions

    def agent_message(self, nudge: dict) -> str:
        """What the main agent receives: where the design is, and what to do with it."""
        proposal_id = nudge.get("proposal_id") or ""
        return render_agent_message(
            self._summary(proposal_id), self.store.kv_get(design_folder_key(proposal_id))
            or "", proposal_id, nudge.get("missed") or (),
            tests_line=self._tests_line(proposal_id))

    def _summary(self, proposal_id: str) -> str:
        p = self.store.get_proposal(proposal_id) or {}
        summary = p.get("summary")
        if isinstance(summary, dict):
            return str(summary.get("summary") or "")
        return str(summary or "")

    def _tests_line(self, proposal_id: str) -> str:
        """What is known about its tests. Hindsight runs them only when
        experiments.final_test_check is on, and then says what failed."""
        t = self.store.gate_features(proposal_id, "1_worker_tests")
        line = ""
        if t.get("passed") is not None or t.get("failed") is not None:
            line = (f"Its last test run, by the engineer in its own box: "
                    f"{t.get('passed') or 0} passed, {t.get('failed') or 0} failed.")
        gate = self.store.gate_features(proposal_id, "2_audit_gate")
        if not gate:
            return (line + " Hindsight did not run tests on it.").strip()
        failures = gate.get("regressions") or []
        if failures:
            shown = "; ".join(str(f)[:200] for f in failures[:10])
            line += (" CHECK THESE: Hindsight's own run on the code it was built on failed "
                     f"existing tests, even after a retry: {shown}.")
        else:
            line += " Hindsight's own test run on it found no regressions."
        return line.strip()

    def record_dismissal(self, proposal_id: str, reason: str) -> None:
        """The user dismissed a delivered proposal; remember the fingerprint
        so the same direction is never re-delivered in this session."""
        p = self.store.get_proposal(proposal_id)
        if p is None:
            return
        ex = self.store.get_exploration(p["exploration_id"])
        if ex is None:
            return
        run = self.store.get_run(ex["run_id"]) if ex["run_id"] else None
        if run is None:
            return
        fp = self._fingerprint(run, ex["strategy"])
        self.store.save_dismissal(ex["session_id"], fp, reason)
        # The next design review sees this, so it does not ask for the same again.
        self.store.kv_set(run_dismissed_key(run["id"]), reason or "dismissed")
        log.info("dismissal recorded: %s (%s)", reason, fp["requirements"])

    # ------------------------------------------------------------ internals

    def _deliver_run(self, run, session_id: str) -> dict:
        proposal = (self.store.get_proposal(run["winner_proposal_id"])
                    if run["winner_proposal_id"] else None)
        if proposal is None:
            self._drop(run, "winner proposal missing")
            return {"run": run["id"], "outcome": "dropped",
                    "reason": "winner proposal missing"}

        ex = self.store.get_exploration(proposal["exploration_id"])

        # Sent as soon as it exists, mid-turn included (step 17). Messages are
        # stored when they arrive, so the check for unseen ones holds at any moment.

        # --- has the user said anything it has not seen? ---------------------
        unseen = self.store.messages_unseen_by(proposal["exploration_id"])
        if unseen and self.cfg.experiments.late_messages == "retry_final":
            self.store.save_delivery(proposal["id"], shown=False,
                                     held_reason="newer_user_message")
            if self.selector is None:
                return {"run": run["id"], "outcome": "held",
                        "reason": "newer_user_message"}
            self.selector.send_back(run, proposal, unseen)
            return {"run": run["id"], "outcome": "sent_back",
                    "reason": "newer_user_message"}

        # --- deliver ---------------------------------------------------------
        text = self._render_nudge(run, proposal)
        nudge_id = f"n-{uuid.uuid4().hex[:8]}"
        self.store.save_nudge(nudge_id, proposal["id"], "user", text)
        if unseen:
            self.store.set_nudge_missed(nudge_id, [m["text"] for m in unseen])
        # The plugin toast pushes this text; the row is the record.
        self.store.mark_nudge_shown(nudge_id, "plugin_toast")
        self.store.save_delivery(proposal["id"], shown=True,
                                 channel="plugin_toast")
        if ex is not None:
            self.store.transition_exploration(ex["id"], "SHOWN", "delivered")
        self.store.transition_run(
            run["id"], "DELIVERED", f"nudge {nudge_id} released"
            + (f"; it has not seen {len(unseen)} newer message(s)" if unseen else ""))
        if self.resume is not None:
            self.resume.keep(proposal["exploration_id"])
        log.info("delivery: run %s proposal %s released", run["id"],
                 proposal["id"])
        return {"run": run["id"], "outcome": "delivered",
                "proposal": proposal["id"]}

    def _drop(self, run, reason: str) -> None:
        if self.selector is not None:
            self.selector.end_run(run["id"], "DROPPED_STALE", reason)
        else:
            self.store.transition_run(run["id"], "DROPPED_STALE", reason)

    def _fingerprint(self, run, strategy: str) -> dict:
        return dismissal_fingerprint(
            json.loads(run["target_requirement_ids_json"] or "[]"), strategy)

    def _render_nudge(self, run, proposal: dict) -> str:
        """The toast's text: the final engineer's summary, labelled as theirs."""
        summary = self._summary(proposal["id"]) or "A redesign is ready."
        return ("Background agents finished a redesign. In their words: "
                + summary)[:600]

    def _basis(self, proposal: dict) -> str:
        # Basis framing:
        # the agent VERIFIES nudges against its repo — a correct-but-stale
        # nudge with no stated basis gets rejected whole. Name the turn the
        # workers built against so the reader can reconcile instead.
        ex = self.store.get_exploration(proposal.get("exploration_id", ""))
        if ex is not None and ex["base_turn_id"]:
            t = self.store.get_turn(ex["base_turn_id"])
            if t is not None:
                return f"your code after conversation message #{t['n']}"
        return "(basis unavailable)"
