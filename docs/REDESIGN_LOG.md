# Redesign log: fast runs, immediate delivery, re-evaluation

Working record for `hindsight-redesign-brief.md`. Each step lists what changed, the setting
that controls it, and anything done differently from the brief.

## The four checks

### 1. Synthetic messages: PASS

Tested on 2026-11-28 with the local OpenCode 2.2.5 build (the version the main session runs),
using a throwaway `opencode serve` and a probe plugin in its project.

- `ctx.session` has a `synthetic` function (keys seen: hook, list, create, get, remove,
  switchAgent, switchModel, prompt, generate, command, compact, synthetic, interrupt, update,
  move, wait, context, instructions). The HTTP API has `POST /api/session/:id/synthetic`.
- **Busy session:** the plugin called `ctx.session.synthetic` 3 s into a turn of eight
  write-then-read steps. The message landed between steps of the same turn (one
  `execution.started`, one `execution.succeeded`), and the agent followed it: its reply ended
  with the requested word.
- **Idle session:** a synthetic message started a new turn, and the agent answered it.
- **How it appears:** in `ctx.session.context` the message has `type: "synthetic"`, not
  `user`. In events, a synthetic message sent to a busy session produced
  `session.inbox.enqueued` with `item.type: "synthetic"`. One sent to an idle session produced
  only `session.inbox.delivered`. A user prompt produces `item.type: "user"`.

### 2. Steering a worker from inside its box: PASS, locally and in a box

Tested with `opencode run --standalone --auto --format json` (the worker invocation) on the
local 2.2.5 build. A plugin in the run's project learned the session id from
`session.execution.started`, watched a folder, and sent a file dropped there 12 s into the run
with `ctx.session.prompt`. The plugin loaded, the message reached the running session, and the
agent applied the new requirement to all six files, including ones written before it arrived.
Confirmed in a worker box on 2026-11-28 (debug run 2): the plugin loaded from the box's
global plugins folder, found the worker's session, and sent a user message that arrived 11 s
after launch into the running session 35 s in.

### 3. Judge reasoning: PASS, with a different model

- `max_output_tokens`, which `make_model_fn` sent, is not honored: a run with it set
  to 4096 wrote 1,698 tokens unaffected, and in the last evaluation 30k-55k.
- `max_tokens` and `max_completion_tokens` are honored, but they cap reasoning and answer
  together. At 800, one call returned no answer at all and the other a cut-off answer.
- `chat_template_kwargs: {enable_thinking: false}` turns reasoning off on GLM-5.3-Flash: two
  critique-sized calls took 5.6 s and 5.1 s with 0 reasoning tokens, against 26 s and about
  1,700 tokens with it on. Full-size GLM-5.3 ignores the switch.
- Kimi-K3, the old judge, is no longer served by Sail ("not supported"). The judge and
  reviewer now default to GLM-5.3-Flash, with the switch in `models.judge_params`. The judge
  is no longer from a different model family than the workers in the evaluation, where
  every role is Flash anyway.

### 4. Box network access: not blocked

A box with the `hindsight-inference-only` policy and one with no policy both reached
pypi.org, github.com, registry.npmjs.org and example.com (HTTP 200). The policy only adds the
model key to calls to the provider's chat endpoint. Workers can install packages mid-run.

## Steps

Branch `redesign-fast`. Tests: 451 pass.

**1. Time limits.** `explore.worker_wall_clock_minutes` = 5, for every worker and the final
one. The 1800 s slack is now `explore.box_slack_seconds` = 300, used for both the polling
deadline and the box lifetime. The worker's last test run is bounded by
`explore.final_test_timeout_seconds` = 120 so it fits inside the slack. Each worker's
result records whether it finished or was cut off.

**2. Council.** Judge reasoning off (check 3), set by `models.judge_params`. The critique
prompt asks for the ranking plus at most three lines per design. Critics and the chairman
already got each design's summary and patch, not its full code; unchanged. `council.reviewers
= 0` skips the critics and the chairman chooses alone (tested). Every model call now stores
seconds and input, output and reasoning tokens in `model_calls`.

**3. Test-weakening check.** No longer rejects a design. Setting
`experiments.reject_weakened_tests`, off.

**4. Final test comparison.** Off: the design is delivered when the final worker finishes.
Setting `experiments.final_test_check`, off. No replacement check.

**5.** The check that drops a design with no real code change is kept.

**6. Secret scan and `.env` exclusion.** `project.protect_secrets` (on by default) controls
both the upload-blocking scan and `DEFAULT_SNAPSHOT_EXCLUDES`. The evaluation turns it off.

**7. Text on arrival.** The plugin sends the message text with `user_message`, and the
coordinator stores it then.

**8. Detect on arrival.** `experiments.detect_on` = `arrival` (or `turn_end`). The detector
runs against the turn's pre-turn snapshot and still gets every earlier message.
Settle check, my choice: a pre-turn snapshot gets no settle wait, only the existing check
that git isn't mid-operation. The turn hasn't started, so nothing of the agent's is being
written yet. If the text didn't arrive (an older plugin), detection falls back to turn end.

**9. Starting code per worker.** The undirected worker starts from the session's first
pre-turn snapshot, and its prompt says it is rebuilding from the session's starting code
with every request known. Directed workers start from the detected message's pre-turn
snapshot. An empty starting folder works: the baseline commit allows an empty tree and the
tarball export writes a valid empty archive (both were broken; fixed and tested).
Deviation: the box environment (the install step) is built from the latest usable snapshot,
not the empty one, so dependencies the project has gained are installed.

**10. Catch-up check.** `experiments.catch_up_check`, on. When a run ends, the detector is
asked once about the messages the delivered design didn't see, or every message since the
run started if it delivered nothing. The detector's latest-request slot takes a list. A yes
starts a new run with the same per-worker starting code.

**11. Messages into running workers.** `council.stream_worker_updates`, on. The coordinator
still writes each new message to `/work/updates/` in each running box; a plugin placed in
the box (`hindsight/box/updates_plugin/`) sends it into the worker's session with
`ctx.session.prompt`. The worker prompt no longer says to read the folder; it says new
messages carry the same weight and that the final JSON must list them under
`messages_accounted_for`. "Messages not seen" is computed from that list.

**12–13. Final worker holds the designs; other boxes end.** Every surviving design is copied
into the final worker's box under `/work/designs/<label>/` (code, summary, transcript), and
the prompt says to start from the summaries. Critics get no transcripts. Then the other
worker boxes are ended. The final box sleeps and is kept for
`experiments.winner_box_ttl_hours`.

**14. REPORT.md.** The final worker writes it (what it built, why it's better, tests and
results, assumptions, messages accounted for). The coordinator adds, under its own heading:
the starting code used, messages not seen, and the time each stage took. The worker's part
is labeled as its own account.

**15. Design folder.** `<hindsight_dir>/designs/<id>/`: `code/`, `REPORT.md` and
`design.diff`. Outside the project. If writing it fails, the error is stored and the design is
still delivered, with no folder in the message.

**16. Event stream.** `GET /stream` (server-sent events) replaces the plugin's poll. Events:
run_started, design_ready, run_ended, plus answer for `hindsight_ask`. A plugin that
connects late gets designs it hasn't been handed first.

**17. Send when ready.** The `busySessions` hold and the wait-until-quiet rule are removed.
Checked on OpenCode 2.2.5 against a stand-in coordinator: a design sent 10 s into a busy turn
was taken in that turn and acknowledged.

**18. Pointer message.** Two or three sentences from the design's summary, the folder and
REPORT.md, the messages it didn't see, and the tools. No diff. It says to finish the current
step first, read the report, inspect and run the design, ask when unclear, and recommend
before changing the project, acting once the user agrees.

**19. Synthetic message.** Sent with `ctx.session.synthetic`. `DELIVERY_MARKER` and its
filters are gone from the plugin, `delivery.py` and the orchestrator.

**20. Tools.** `hindsight_ask` (returns at once; the answer arrives as a synthetic message),
`hindsight_run`, `hindsight_diff` (against the project as it is when called),
`hindsight_status`, `hindsight_explore`, `hindsight_dismiss`. Show, adopt and undo are
retired, with their API routes and CLI commands. Deviation: dismiss still requires the user
to have named the design id, now read from the session's messages instead of `lastUserText`.
`hindsight/adopt.py` stays only because the evaluation's fork mode uses it.

**21. Toasts and limits.** Three toasts from the stream: run started, design delivered (View
opens REPORT.md; how a window opens a file isn't verified, so it falls back to showing the
path), run ended with nothing. No adopt or dismiss buttons. `interrupts.max_per_session`
(3) and `interrupts.min_turns_between` gate run starts. Deviation: `min_turns_between`
default is 1, not 5. At 5, most benchmark tasks (4–5 checkpoints) would allow one run and
block the catch-up check. `min_minutes_between` is still unread.

Also removed: the model call that wrote the toast sentence (it now uses the design's
summary).

## Evaluation

Plan: `eval/lab/PREREG_redesign_eval.md`, written before any run.

Changes to the runner (`scripts/evocode_pilot.py`): `--all-at-once` (ceiling check),
`--repeats`, `--final-wait-minutes` (the end-of-task wait cap; the catch-up check may start
at most one more run after the last checkpoint), and workers now use the 5-minute default.
The agent runs in its own box, so the coordinator can't reach its session; a small plugin in
that box (`hindsight/eval/inbox_plugin/`) sends designs ready during a turn into that turn
with `ctx.session.synthetic`. Designs ready between turns go in at the next gap.

## Debug runs (not results)

A three-checkpoint task I wrote (`inventory_debug`, a small inventory CLI; round 2 adds
warehouses), Hindsight on, every role GLM-5.3-Flash. Two runs, about $0.20 in all.

- Detection on arrival said yes at round 2 within 7 s both times. Choosing directions took
  151 s and 161 s (the reviewer model, reasoning on). 5 workers launched each time.
- **Workers produced almost nothing.** Run 1: 5 of 5 ran out of time with empty patches.
  Run 2: 4 of 5 empty, and one changed 85 lines. Each worker's 5 minutes went on two or three
  model steps of 90–235 s. Locally, the same kind of "write the program" step reasoned to
  the 32,000-token cap with no output on 2 of 4 tries, and took 152 s when it didn't.
- The council is fast now: three critiques took 1–4 s and the chairman 3 s (run 2). The
  chairman sent nothing: the lone design wasn't better than the current code.
- The catch-up check ran after each run ended (77 s and 17 s) and said no (round 3 is
  additive). The end-of-task wait was 52 s and 39 s, not capped.
- The main agent took 92, 137 and 182 s per checkpoint on this small task (run 2).
- The eval inbox plugin loaded in the agent's box and found its session every turn. No
  design was delivered, so mid-turn delivery to the agent is not yet tested live.
- Turning worker reasoning off through OpenCode's model options
  (`chat_template_kwargs.enable_thinking=false`) did not work: the first step still reasoned
  to the 32,000-token cap. After the cap, the next step wrote the 203-line file quickly.

## Changes after the ceiling check (2026-11-29, asked for by the user)

- **Tools cut to two.** `hindsight_status`, `hindsight_run`, `hindsight_diff` and
  `hindsight_dismiss` are gone from the plugin; `hindsight_run`/`hindsight_diff` routes and
  code went too. The agent reads, compares and runs the design folder with its own tools.
  The delivery message now says the folder has no installed dependencies and to check that
  imports load from it, not from the project. `hindsight_ask` and `hindsight_explore` stay.
- **Turn end sends only the user's messages.** Nothing read the agent's replies: the detector
  and directions read `role='user'` only (`store.user_text_for_session`).
- **Worker reasoning is kept.** OpenCode's `--format json` stream leaves reasoning out, but
  `opencode session export` includes it (checked on a local session). The box driver now
  exports the worker's session to `/work/session.json` after the agent stops, even when it
  was killed by its time limit; the coordinator stores it in `worker_sessions`.
- **Eval:** the turn-end event carries only the user's message, as the plugin's does. The
  simulated consent was already never reported to the coordinator, so it cannot reach the
  detector. Code recorded after a design is applied is now committed as
  `round-<n>-after-design-<k>`.
- **Code Mode.** OpenCode 2.2.5 puts every tool not marked `codemode: false` inside its
  `execute` tool when Code Mode is allowed (read from the installed binary), so the plugin's
  tools are Code Mode tools already. Checked live (OpenCode 2.2.5, GLM-5.3-Flash, a fake
  coordinator): the model called `execute` with `await tools.hindsight_ask({design,
  question})`, the coordinator got `POST /designs/p-test/ask`, and the reply came back.

## Worker reasoning (2026-11-29, during the main comparison)

The first Hindsight runs of the main comparison had 4 of 5 workers per run out of time with
no code, even at 15 minutes. The saved worker sessions (`worker_sessions`) showed why:
after two quick steps, each directed worker spent single steps of 146-633 s reasoning
(roughly 30,000-128,000 characters) and ended them with no tool call or text. Only the
open worker got past it.

- On the API, GLM-5.3-Flash with default reasoning spent 197 s and its whole 8,000-token
  budget reasoning on a small coding prompt and returned nothing; `reasoning_effort: "low"`
  answered in 5 s; `"none"` is rejected (400).
- OpenCode's model option `reasoningEffort: "low"` arrives at the provider as
  `"reasoning_effort": "low"` (recorded with a local stand-in server). The earlier switch,
  `chat_template_kwargs`, is not passed through, which is why it did nothing.
- Workers now get `models.worker_options = {"reasoningEffort": "low"}`, written into the
  box's opencode.json (`driver.write_opencode_config`). The main agent keeps its default.
- Local OpenCode on this Mac often takes minutes to start a run in a fresh home folder, so
  local timing probes were not used.

### During the 36-task run (2026-11-29)

- About 08:40 the laptop hit its per-user process limit: two Pioneer DJ helper daemons (FwUpdateManagerd, DDJ-FLX10 AutoLauncherd) had left about 1,050 zombie children. Both were stopped and the zombies cleared. Neither eval logged an error, because they work over the network. The watchdog now also wakes if zombies pass 400.
- The Hindsight setup waits often at the box limit (about 25 running boxes). Five Hindsight tasks at once each want a main box plus five workers. This is slower, not wrong. Sleeping winner boxes don't count toward the limit.
- Winner boxes were left asleep after each Hindsight task ended: the eval never sent a session end, so nothing released them. Losers were already ended at selection. Fixed: the episode now ends kept winners at shutdown (test added). The running eval started before this fix, so a scratch script ends finished tasks' winners on each watchdog check (10 ended at about 10:40).
