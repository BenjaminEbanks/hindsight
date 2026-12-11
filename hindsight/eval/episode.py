"""Eval episode runner.

One episode = one staged task + one main-agent harness + (for treatment
arms) the full Hindsight pipeline driven through the same SessionEvent
surface production uses. Everything that happens in an episode is the real
machinery: design review, gate, edge-case engine, redesign runs,
selection, delivery. Nothing is simulated except the human.

The episode serializes stage boundaries (wait for background quiet after
each turn) so measurements are deterministic: nudges arrive at a known
point, and the fork-at-nudge logic (M-F(c)) can branch there.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from ..config import HindsightConfig
from .. import quiet as quiet_mod
from ..delivery import render_agent_message
from ..store import design_folder_key
from ..sources.base import SessionEvent
from ..trace import build_timeline, render_timeline
from .scoring import HiddenTestResult, run_hidden_tests
from .tasks import Task

log = logging.getLogger("hindsight")

SIMULATED_CONSENT = ("Thanks. Go ahead and apply what you recommend, whether that is "
                     "all of it, part of it or only its ideas. If you recommend none "
                     "of it, leave the code as it is.")

# Settings that make an episode fast enough to measure; every one of them
# is a spec-Section-8 experiment knob, legitimately overridable per
# episode (spec: "all overridable per eval episode").
DEFAULT_OVERRIDES: dict[str, float] = {
    "settle_seconds": 0.5,
    "quiet_poll_seconds": 1.0,
    "flush_timeout": 60.0,
}


@dataclass
class EpisodeResult:
    task_id: str
    arm: str
    turns: int
    nudges: list[dict] = field(default_factory=list)
    runs: list[dict] = field(default_factory=list)
    final: Optional[HiddenTestResult] = None
    spend_usd: float = 0.0
    quiet_error: str = ""

    @property
    def nudge_count(self) -> int:
        return len(self.nudges)


class EvalEpisode:
    def __init__(
        self,
        task: Task,
        repo_dir: str | Path,
        *,
        main_agent,
        hindsight: bool = True,
        hindsight_home: str | Path | None = None,
        sail=None,
        model_fn=None,
        judge_model_fn=None,
        settings_overrides: dict | None = None,
        models_override: dict[str, str] | None = None,
        relay_nudges: bool = False,
        relay_diff: bool = False,
        session_id: str = "eval",
        arm: str = "treatment",
        quiet_timeout: float = 2400.0,
        extra_stages: list | None = None,
        on_nudge=None,
        configure: Callable[[HindsightConfig], None] | None = None,
        reviewer_model_fn=None,
        max_diff_chars: int | None = None,
        agent_has_tools: bool = True,
    ):
        # Runs last on the episode's config; benchmarks set their project up here.
        self.configure = configure
        self.reviewer_model_fn = reviewer_model_fn
        # The agent here has no hindsight_show, so a cut-off diff cannot be finished.
        self.max_diff_kwargs = {"max_diff_chars": max_diff_chars} if max_diff_chars else {}
        self.max_diff_kwargs["has_tools"] = agent_has_tools
        self.task = task
        self.repo_dir = Path(repo_dir)
        self.main_agent = main_agent
        self.hindsight = hindsight
        self.hindsight_home = (Path(hindsight_home) if hindsight_home
                               else self.repo_dir.parent / "hs")
        self.sail = sail
        self.model_fn = model_fn
        self.judge_model_fn = judge_model_fn
        self.overrides = {**DEFAULT_OVERRIDES, **(settings_overrides or {})}
        # Weak-model experiments: field-name -> model id for
        # hindsight/ModelsConfig (worker, reviewer, judge, ...).
        # Applied in _build_orchestrator; unknown fields raise loudly
        # instead of being silently ignored.
        self.models_override = dict(models_override or {})
        # Relay arm: the simulated user passes a newly shown
        # nudge to the main agent with their NEXT stage message (found
        # In the plain treatment arm the nudge text is only
        # "shown" to the simulated user, who never relays it — so
        # treatment == baseline + waiting, and no information effect is
        # measurable without adoption). False keeps the historical
        # treatment-arm semantics.
        self.final_wait: dict = {}
        self._mid_turn: dict[str, dict] = {}
        self.mid_turn_deliveries: list[dict] = []
        self.relay_nudges = relay_nudges
        # Diff delivery: the redesign's FULL
        # DIFF goes to the main agent in-chat (agent-mediated delivery)
        # — the agent audits it and decides whether to incorporate. The
        # user gets a pointer notification, and can ask the agent about
        # the change. Text-only relay (relay_nudges) stays available for
        # the "what should a nudge carry?" comparison.
        self.relay_diff = relay_diff
        if relay_diff and not relay_nudges:
            raise ValueError(
                "relay_diff requires relay_nudges (the diff rides the "
                "same relay queue — never a silent no-op)")
        if arm == "full_context" and self.hindsight:
            raise ValueError(
                "the full_context arm measures the main agent with "
                "everything stated up front — hindsight must be OFF")
        self.holds: list[dict] = []
        self._relay_queue: list[dict] = []        # Episode-level knobs may arrive in settings_overrides too; pull
        # them out so they are not silently no-oped by the setattr guard.
        # (The override only applies when the explicit parameter was left
        # at its default — found the old code assigned from
        # settings_overrides first and then clobbered it with the default
        # parameter, so the override never took effect.)
        if "quiet_timeout" in self.overrides and quiet_timeout == 2400.0:
            quiet_timeout = float(self.overrides.pop("quiet_timeout"))
        self.session_id = session_id
        self.arm = arm
        self.quiet_timeout = quiet_timeout
        # Baseline B appends a final redesign stage; fork arms resume the
        # remaining stages. Callers pass the full stage list to run.
        self.extra_stages = extra_stages or []
        # on_nudge(nudge: dict, stage_index: int) fires at a stage boundary
        # when a nudge was newly SHOWN during that stage's quiet wait
        # (fork-at-nudge snapshots here). The orchestrator is exposed as
        # .orch while run() is in flight for exactly this purpose.
        self.on_nudge = on_nudge
        self._seen_nudge_ids: set[str] = set()
        self.orch = None

    # -------------------------------------------------------------- public

    def run(self, stages: list | None = None) -> EpisodeResult:
        """Run the (remaining) stages of the task through the episode."""
        stages = (stages if stages is not None else self.task.stages) \
            + list(self.extra_stages)
        # Arm 2: everything stated up front,
        # one turn, hindsight off — the information ceiling against
        # which streamed (baseline) and streamed+background
        # (treatment/treatment_diff) are read.
        if self.arm == "full_context":
            return self._run_full_context(self._brief_stages(stages), stages)
        orch =self._build_orchestrator() if self.hindsight else None
        self.orch = orch
        stop_forwarding = threading.Event()
        if orch is not None and getattr(self.main_agent, "deliver_mid_turn", None):
            threading.Thread(target=self._forward_mid_turn, args=(orch, stop_forwarding),
                             daemon=True, name="episode-mid-turn").start()
        try:
            for i, stage in enumerate(stages):
                # Production event order: the user
                # message arrives BEFORE the agent works, so the pre-turn
                # snapshot captures the repo as the agent found it. Doing
                # it after main_agent.send() made every turn's pre and
                # post snapshots identical (turn_files always empty, the
                # ledger's changed_files always "(none)") — which is why
                # no live probe ever recorded design assumptions, fired
                # the gate, or delivered a nudge .
                # Relay arm: nudges shown during the
                # PREVIOUS stage's quiet wait ride along with this
                # message — the simulated user mentions them, as a real
                # user would ("while you were working I got this note...").
                if stage.closing:
                    # Everything delivered has to arrive before the wrap-up,
                    # including when stages did not wait for the background.
                    self._wait_background(orch, label="before closing")
                    self._fire_nudge_hook(orch, i)
                    self._hand_over_designs()
                message = stage.message
                if stage.closing:
                    # Not observed by Hindsight: anything built from this
                    # turn could never reach the agent.
                    self.main_agent.send(message)
                    continue
                self._emit_user_message(orch, i, message)
                reply = self.main_agent.send(message)
                self._emit_turn_completed(orch, i, message, reply)
                # Waiting for the background gives every result a free pass
                # to arrive first. A gap sends the next request on a clock,
                # as a real user would, so runs and messages can overlap.
                gap = float(self.overrides.get("stage_gap_seconds") or 0)
                if gap and orch is not None:
                    orch.flush(timeout=self.overrides["flush_timeout"])
                    time.sleep(gap)
                    orch.flush(timeout=self.overrides["flush_timeout"])
                    orch.delivery.maybe_deliver(self.session_id)
                    if self.overrides.get("wait_for_run"):
                        self._hold_for_run(orch, i)
                else:
                    self._wait_background(orch, label=f"stage {i + 1}")
                self._fire_nudge_hook(orch, i)
                self._hand_over_designs()
            # The end-of-task wait: the task is finished only when the background has
            # stopped too. After the last request the catch-up check may start at most
            # one more run, and the wait is capped (quiet_timeout); hitting the cap is
            # recorded so those tasks can be reported separately.
            if orch is not None:
                started = time.time()
                orch.cfg.interrupts.max_per_session = min(
                    orch.cfg.interrupts.max_per_session,
                    len(orch.store.runs_started(self.session_id)) + 1)
                quiet = self._wait_background(orch, label="final")
                self._fire_nudge_hook(orch, len(stages))
                self._hand_over_designs()
                self.final_wait = {"seconds": round(time.time() - started),
                                   "capped": not quiet,
                                   "runs_started": len(orch.store.runs_started(
                                       self.session_id))}
            return self._score(orch, turns=len(stages))
        finally:
            stop_forwarding.set()
            self.orch = None
            if orch is not None:
                # The episode is the session's end: no more questions can come,
                # so the winners kept asleep for them are done.
                for session_id in list(orch.store.kept_boxes()):
                    try:
                        orch.resume.release_session(session_id)
                    except Exception:  # noqa: BLE001 - cleanup must not mask the result
                        log.warning("could not release the kept box of %s", session_id)
                orch.shutdown()

    # ------------------------------------------------------------ internals

    @staticmethod
    def _brief_stages(stages) -> list:
        return [s for s in stages if not s.closing]

    def _run_full_context(self, stages, all_stages=None) -> EpisodeResult:
        """Arm 2: the user states every request up front in
        one brief — the same information the streamed arm receives, but
        nothing arrives late. One design turn (plus the closing turn every
        arm gets, if any); the agent designs once with complete knowledge;
        hindsight stays off. Graded identically (final repo vs hidden
        tests)."""
        closing = [s for s in (all_stages or []) if s.closing]
        brief = (
            "We're planning this properly — here is EVERYTHING we will "
            "need, stated up front, in the order it would have come up. "
            "Please build the complete solution for all of it now:\n\n"
            + "\n\n".join(f"({i + 1}) {s.message}"
                          for i, s in enumerate(stages)))
        self._emit_user_message(None, 0, brief)
        reply = self.main_agent.send(brief)
        self._emit_turn_completed(None, 0, brief, reply)
        for stage in closing:
            self.main_agent.send(stage.message)
        return self._score(None, turns=1 + len(closing))

    def _pointer(self, proposal_id: str) -> str:
        """The delivery as the agent in its own box reads it: the folder is copied there."""
        folder = self.orch.store.kv_get(design_folder_key(proposal_id)) or ""
        share = getattr(self.main_agent, "share_folder", None)
        if share and folder:
            folder = share(f"design-{proposal_id}", folder)
        missed = next((d["missed"] for d in self.orch.store.pending_agent_deliveries(
            self.session_id) if d["proposal_id"] == proposal_id), [])
        return render_agent_message(
            self.orch.delivery._summary(proposal_id), folder, proposal_id, missed,
            has_tools=self.max_diff_kwargs.get("has_tools", True),
            tests_line=self.orch.delivery._tests_line(proposal_id))

    def _forward_mid_turn(self, orch, stop: threading.Event) -> None:
        """Step 17 in the evaluation: a design ready while the agent is in a turn goes
        into that turn at once, through the agent's inbox. One ready between turns waits
        for the next boundary, where _hand_over_designs gives it a turn of its own."""
        q = orch.bus.subscribe()
        try:
            for ev in orch.bus.listen(q, keepalive=1.0, stop=stop):
                if ev is None or ev.get("type") != "design_ready" \
                        or ev.get("session_id") != self.session_id:
                    continue
                if not getattr(self.main_agent, "busy", False):
                    continue
                try:
                    text = self._pointer(ev["design_id"])
                    if self.main_agent.deliver_mid_turn(ev["delivery_id"], text):
                        self._mid_turn[ev["delivery_id"]] = {
                            "design_id": ev["design_id"], "written_at": time.time()}
                except Exception:  # noqa: BLE001 - it is handed over at the boundary instead
                    log.exception("mid-turn delivery failed")
        finally:
            orch.bus.unsubscribe(q)

    def _settle_mid_turn(self) -> None:
        """After a turn: designs the agent took mid-turn get the simulated user's reply;
        any the turn ended too soon to take are handed over normally."""
        status = getattr(self.main_agent, "inbox_status", None)
        if not getattr(self, "_mid_turn", None) or status is None:
            return
        sent, unsent = status()
        for nudge_id, info in list(self._mid_turn.items()):
            if nudge_id in sent:
                self._seen_nudge_ids.add(nudge_id)
                self.mid_turn_deliveries.append({"nudge_id": nudge_id, **info})
                self.main_agent.send(SIMULATED_CONSENT)
                del self._mid_turn[nudge_id]
            elif nudge_id in unsent:
                del self._mid_turn[nudge_id]  # not taken: the boundary hand-over sends it

    def _hand_over_designs(self) -> None:
        """The plugin's job in a real session: at a turn boundary, a ready design
        becomes its own agent turn. The agent reports and waits for the user, so
        the simulated user answers. Hindsight does not observe these turns."""
        if not self.relay_nudges:
            self._relay_queue = []
            return
        self._settle_mid_turn()
        items, self._relay_queue = self._relay_queue, []
        for nudge in items:
            if nudge.get("id") in self._mid_turn_taken():
                continue
            folder = self.orch.store.kv_get(design_folder_key(nudge.get("proposal_id"))) or ""
            # The agent works in its own box: the design folder goes there.
            share = getattr(self.main_agent, "share_folder", None)
            if share and folder:
                folder = share(f"design-{nudge.get('proposal_id')}", folder)
            self.main_agent.send(render_agent_message(
                self.orch.delivery._summary(nudge.get("proposal_id") or ""), folder,
                nudge.get("proposal_id") or "",
                json.loads(nudge.get("missed_json") or "[]"),
                has_tools=self.max_diff_kwargs.get("has_tools", True),
                tests_line=self.orch.delivery._tests_line(nudge.get("proposal_id") or "")))
            self.main_agent.send(SIMULATED_CONSENT)

    def _mid_turn_taken(self) -> set[str]:
        return {d["nudge_id"] for d in getattr(self, "mid_turn_deliveries", [])}

    def _fire_nudge_hook(self, orch, stage_index: int) -> None:
        """Call on_nudge for every nudge newly shown during this stage's
        quiet wait (delivery happens inside _wait_background)."""
        if orch is None:
            return
        if self.on_nudge is None and not self.relay_nudges:
            return
        # The proposal's patch + facts ride along for the diff arm
        # (agent-mediated delivery); harmless for text relay.
        rows = orch.store._query(
            "SELECT n.id, n.proposal_id, n.text, n.shown_at, n.channel, n.missed_json, "
            "p.patch_blob, p.summary_json, e.base_turn_id "
            "FROM nudges n JOIN proposals p ON n.proposal_id=p.id "
            "JOIN explorations e ON p.exploration_id=e.id "
            "WHERE e.session_id=? AND n.shown_at IS NOT NULL "
            "ORDER BY n.shown_at", (self.session_id,))
        basis = {}
        for row in rows:
            t = orch.store.get_turn(row["base_turn_id"] or "")
            if t is not None:
                basis[row["base_turn_id"]] = t["n"]
        for row in rows:
            if row["id"] in self._seen_nudge_ids:
                continue
            self._seen_nudge_ids.add(row["id"])
            item = dict(row)
            item["basis_turn_n"] = basis.get(row["base_turn_id"])
            self._relay_queue.append(item)
            if self.on_nudge is not None:
                self.on_nudge(dict(row), stage_index)

    def _build_orchestrator(self):
        from ..orchestrator import Orchestrator

        cfg = HindsightConfig(project_dir=self.repo_dir,
                              hindsight_home=self.hindsight_home)
        cfg.project.test_command = self.task.test_command
        for key, value in self.models_override.items():
            if not hasattr(cfg.models, key):
                raise ValueError(
                    f"models_override: unknown ModelsConfig field {key!r} "
                    f"(valid: {', '.join(type(cfg.models).model_fields)})")
            setattr(cfg.models, key, value)
        if "worker_poll_seconds" in self.overrides:
            cfg.explore.poll_interval_seconds = self.overrides["worker_poll_seconds"]
        for key, value in self.overrides.items():
            try:
                setattr(cfg.experiments, key, value)
            except (ValueError, AttributeError):
                pass  # not an experiments knob (e.g. episode-only setting)
        if self.configure is not None:
            self.configure(cfg)
        kwargs = {}
        if self.model_fn is not None:
            kwargs["model_fn"] = self.model_fn
        if self.reviewer_model_fn is not None:
            kwargs["reviewer_model_fn"] = self.reviewer_model_fn
        if self.judge_model_fn is not None:
            kwargs["judge_model_fn"] = self.judge_model_fn
        if self.sail is not None:
            kwargs["sail"] = self.sail
        return Orchestrator(cfg, **kwargs)

    def _emit_user_message(self, orch, n: int, user_text: str) -> None:
        """Emit the user_message event (pre-turn snapshot) BEFORE the agent
        works — production order. See run()."""
        if orch is None:
            return
        # With its text, as the plugin sends it: detection runs on arrival.
        orch.handle_event(SessionEvent(
            kind="user_message", session_id=self.session_id, turn_id=f"m{n}",
            messages=[{"id": f"m{n}", "role": "user", "text": user_text,
                       "arrival": True}],
            ts=time.time()))
        orch.flush()

    def _emit_turn_completed(self, orch, n: int, user_text: str,
                             reply: str) -> None:
        """Emit turn_completed (post-turn snapshot) after the agent works."""
        mid, aid = f"m{n}", f"a{n}"
        if orch is None:
            return
        orch.handle_event(SessionEvent(
            kind="turn_completed", session_id=self.session_id, turn_id=mid,
            message_ids=[mid, aid],
            # Only the user's message, as the plugin sends it.
            messages=[{"id": mid, "role": "user", "text": user_text}],
            ts=time.time()))
        orch.flush()

    def _hold_for_run(self, orch, stage_index: int) -> None:
        """Holds the next request until a running redesign ends, to test whether a design
        helps when it arrives in time. Each hold is recorded, because a real user wouldn't
        wait: a hold over a run is a design that would have landed late."""
        run_active = bool(orch.store.session_has_active_run(self.session_id))
        if not run_active and self._quiet(orch):
            return
        started = time.time()
        self._wait_background(orch, label=f"hold after stage {stage_index + 1}")
        self.holds.append({"after_stage": stage_index + 1, "run_active": run_active,
                           "next_request_was_due": started,
                           "held_seconds": round(time.time() - started)})

    def _wait_background(self, orch, label: str = "") -> bool:
        """Block until the background machinery has nothing in flight:
        settle + idle have had their window, no live explorations, no runs
        in active states."""
        if orch is None:
            return True
        # Let the settle and idle timers fire first (their windows are the
        # overridden, short ones).
        poll = self.overrides["quiet_poll_seconds"]
        time.sleep(self.overrides["settle_seconds"] + poll)
        deadline = time.time() + self.quiet_timeout
        last_log = 0.0
        while time.time() < deadline:
            # An undrained event queue is not quiet: the turn handler can
            # be blocked behind a long callback (e.g. an edge search under
            # the guard), and the latest RECORDED turn looking complete
            # says nothing about events still in flight (found live
            # The fork episode's final turn was never recorded
            # because its handler queued behind a stuck edge search).
            if not orch.flush(timeout=self.overrides["flush_timeout"]):
                time.sleep(poll)
                continue
            if self._quiet(orch):
                return True
            # The plugin's question at a gap between turns; the agent is
            # between turns whenever this episode is waiting.
            if self._delivery_pending(orch):
                orch.delivery.maybe_deliver(self.session_id)
            if time.time() - last_log > 60:
                last_log = time.time()
                log.info("episode %s: waiting for background (%s)",
                         label, self._active_summary(orch))
            time.sleep(poll)
        log.warning("episode %s: quiet timeout after %.0fs", label,
                    self.quiet_timeout)
        return False

    def _quiet(self, orch) -> bool:
        return quiet_mod.quiet(orch, self.session_id)

    def _delivery_pending(self, orch) -> bool:
        return quiet_mod.delivery_pending(orch.store, self.session_id)

    def _active_summary(self, orch) -> str:
        rows = orch.store._query(
            "SELECT state, COUNT(*) AS n FROM runs WHERE session_id=? "
            "GROUP BY state", (self.session_id,))
        runs = ", ".join(f"{r['state']}x{r['n']}" for r in rows) or "no runs"
        return runs

    def _score(self, orch, turns: int) -> EpisodeResult:
        result = EpisodeResult(task_id=self.task.id, arm=self.arm, turns=turns)
        result.final = run_hidden_tests(self.task, self.repo_dir)
        if orch is not None:
            store = orch.store
            result.nudges = [
                {"proposal_id": n["proposal_id"], "text": n["text"],
                 "shown_at": n["shown_at"]}
                for n in store._query(
                    "SELECT n.* FROM nudges n JOIN proposals p "
                    "ON n.proposal_id=p.id JOIN explorations e "
                    "ON p.exploration_id=e.id WHERE e.session_id=? "
                    "AND n.shown_at IS NOT NULL", (self.session_id,))]
            (self.hindsight_home / "trace.txt").write_text(
                render_timeline(build_timeline(store, self.session_id)) + "\n")
            result.runs = [
                {"id": r["id"], "state": r["state"],
                 "exit_reason": r["exit_reason"],
                 "winner": r["winner_proposal_id"]}
                for r in store._query(
                    "SELECT * FROM runs WHERE session_id=?", (self.session_id,))]
            spend = store._query(
                "SELECT SUM(usd) AS s FROM costs")
            result.spend_usd = round(spend[0]["s"] or 0.0, 4) if spend else 0.0
        return result
