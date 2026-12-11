# Hindsight: design

The single design document for this project. Last updated 2026-11-04.

## The idea

A coding agent builds one request at a time, so its early decisions are made without
knowing what comes later. It tends to fit each new request in with the smallest change
and rarely revisits those decisions.

Hindsight watches an OpenCode session. When a request changes something that held
before, background workers in Sailboxes rebuild the code knowing everything the user has
asked for. The result goes back to the main agent as a suggestion.

| | Main agent | Background workers |
|---|---|---|
| Strengths | Talks to the user; has their tools and data; knows the latest code | See the whole conversation at once; can try several designs in parallel |
| Weaknesses | Anchored on earlier decisions | Can't talk to the user; can fall behind the conversation |

The design plays to both. Workers supply the hindsight. The main agent and the user
decide what, if anything, to use.

Whether the suggestions improve the code is **not yet shown**. See [Evaluation](#evaluation).

## How it works

```
 User message arrives
         |
 1. Record: store the message, snapshot the code as it was before the turn
         |
 2. Detect: did the requirements change?  -- no --> wait for the next message
         | yes
 3. The auditor names 2-5 directions. One worker each, from the code at that message,
    plus one with none, rebuilding from the session's starting code.
    New user messages reach running workers in their own sessions.
         |
 4. Free check: does the design change real code?
         |
 5. Critics, then a chairman picks a design -- nothing better --> send nothing
         |
 6. Final worker finishes it, with every surviving design in its box, writes REPORT.md
         |
 7. Deliver at once, even mid-turn: a short pointer to the design folder
         |
 8. Agent finishes its step, reads, runs, asks -> recommends -> user decides -> agent acts
         |
 9. When the run ends: one catch-up check on what the design didn't see
```

1. **Record.** The plugin sends each user message as it arrives, and each turn's code is
   snapshotted to a private git repository, separate from the user's own. A snapshot is
   usable once the files have settled, no merge or rebase is in progress, and the turn
   wasn't aborted. The snapshot taken before a turn gets only the git check: the turn
   hasn't started, so nothing is being written.
2. **Detect.** From the second message on, as soon as a message arrives
   (`experiments.detect_on`), a model reads the earlier requests, the latest request or
   requests, the code before the turn and past runs, and answers one question: does the
   latest request change something that held before? It does not read replies, tool calls
   or test results. Detection is skipped while the session has a run, and runs are limited
   per session (`interrupts`).
3. **Workers.** After a yes, the auditor names 2 to 5 structurally different directions.
   Each gets a worker that starts from the code as it was at the detected message. One more
   worker gets no direction and starts from the session's starting code with every request
   known, to cover what the auditor missed. If choosing directions fails, only that open
   worker runs. The user's verbatim messages are their specification. Every worker must build
   a redesign and say what it makes better and what it costs. Workers have 5 minutes; at 80%
   of that they are told to wrap up, and code from one that runs out is kept and labelled
   unfinished. A plugin in each box sends new user messages into the worker's session as
   they arrive, and the worker's final JSON lists which messages it accounted for.
4. **Free check.** A design that changes no product code is dropped. Comments,
   docstrings, project metadata and prose don't count. The test-weakening check no longer
   rejects anything (`experiments.reject_weakened_tests`): a rebuild from the starting code
   has none of the old tests.
5. **Council.** Critics review the designs anonymously, from each design's summary and
   patch, and give a ranking plus at most three lines per design. The judge model runs
   with reasoning off. A chairman picks one, plans what to change in it, borrowing from the
   others, or decides none is worth sending. With `council.reviewers = 0` the chairman
   chooses alone.
6. **Final worker.** Starts with the chosen design in place, with every surviving design
   copied to `/work/designs/<label>/` (code, summary, transcript), and makes the plan's
   changes. The other worker boxes end. It writes `REPORT.md`: what it built, why it's better,
   what it tested, what it assumed, and which messages it accounted for. The coordinator adds
   what it knows for certain: the starting code, the messages not seen, and stage times.
   Nothing re-tests the design before delivery (`experiments.final_test_check`), so the
   evaluation sees failures instead of having them filtered out.
7. **Deliver.** The design is written outside the project, to
   `<hindsight_dir>/designs/<id>/` (`code/`, `REPORT.md`, `design.diff`), and a pointer
   goes to the session at once as a synthetic message: two or three sentences on what
   changed, the folder, the report, the messages it didn't see, and the tools. No diff.
   In OpenCode Desktop the user gets three toasts: a run started, a design was delivered
   (View opens the report), and a run ended with nothing.
8. **Decide.** The agent finishes the step it is on, reads the report, and inspects, compares
   and runs the design with its own tools in the design's folder (which has no installed
   dependencies, so it installs what it needs there). It asks the final worker
   (`hindsight_ask`; the answer arrives as a message), which had every design the run made.
   That box sleeps after delivery and wakes on a question; the other workers' boxes are
   deleted, and each worker's whole OpenCode session, reasoning included, is kept in the
   coordinator's database (`worker_sessions`). The agent tells the
   user what it recommends and changes nothing until they agree, then makes the edits itself.
9. **Catch up.** When a run ends, the detector is asked once about the messages the design
   didn't see, or every message since the run started if it sent nothing. A yes starts a new
   run.

One run at a time per session. A failed run doesn't block the next one.

## Key decisions

### Detection

| Decision | Why | Replaced |
|---|---|---|
| Detect changed requirements only | It can be checked against the requests, while "would you structure this differently?" is a matter of taste and fits almost any code | Asking whether the code needs a redesign. On Flash that said no on every live review across 4 SlopCodeBench tasks, and looked like it stopped at "the code already works" |
| Whether the agent already handled the change doesn't matter | Hindsight's value is in the case where it was made to work the quick way | "Judge the code as it stands" |
| Small edits don't count | A renamed field shouldn't start six workers | Unchanged |
| A model reads requests and code directly | The ledger paraphrased the user's words, a rewording counted as a change, and most of its fields had no readers. It also scored low on a small synthetic set (recall 0.78, precision 0.24, F1 0.37) | Requirements ledger, drift score, edge-case search, dissatisfaction detector |
| No minimum turn or quiet period | Fixed thresholds were guesses. Early firing has the longest payoff, and a gate at turn 4 or 5 leaves little to measure on a short task. Revisit with data | Minimum turns, idle timers |
| Detect on arrival, against the code before the turn | Workers start a whole turn earlier, from code the agent hasn't yet bent to the new request | Detecting after the turn ended |
| A catch-up check when a run ends | Detection is skipped during a run, so a change made then was never looked at | Nothing |

### Workers and selection

| Decision | Why | Replaced |
|---|---|---|
| The auditor chooses the directions, plus one open worker | Parallel workers are best spent on different structures, which depend on the code. The count follows from how many real alternatives exist. The open worker covers the auditor's blind spots. Not yet shown to work | Six fixed roles, whose prompts mostly asked for audits; difficulty-scaled workers, which only sized the team |
| Every worker must redesign | Told that leaving the code alone was valid, 28 of 45 designs changed no real code, and those we read kept the same structure | Workers deciding whether to change anything |
| Critics and the chairman can decide to send nothing | Workers can no longer say no, so the choice moves to where the designs can be compared with the current code | Workers saying the design fits |
| The spec is the user's verbatim words; no invented requirements | Workers told that edge tests "are why you are here" chase what a model imagined. In lab tests, audit workers given the requests rescued 30 of 42 failing checkpoints (not independent: 7 checkpoints, 3 tasks), against 5 of 14 aimed at edge tests. Redesign workers haven't had this test | Edge tests, ledger as spec, hidden tests |
| One finishing worker continues the chosen design's code | Rebuilding from a text plan flattened designs into moved code, and 3 of 4 final workers ran out of time or lost their connection doing it. Not yet shown to fix this | Pairwise judge, port worker, delivering the best individual design, final worker building from the plan alone |
| Critics read whole designs and the current code | Seeing the first 6,000 characters of a patch, they couldn't judge structure | Patch excerpts |
| Out of time keeps the code, labelled | Time-limited work was thrown away: 5 of 21 workers in one trial | Refusing the worker |
| Five-minute workers | A design should arrive about one turn after the change, not several turns later | 45 minutes |
| No test check before delivery | Filtering designs before delivery would hide the failures the evaluation is meant to show. The agent can run the design itself | Final test run on the design's base, with a retry |

### Staleness and delivery

| Decision | Why | Replaced |
|---|---|---|
| Don't merge onto the latest code | A merge conflict threw away a design whose ideas were still useful. It says the code moved, not that the design is wrong | `git apply --3way` rebase, conflict retries |
| Deliver stale designs and say how far behind | The main agent knows the current code, so it can reconcile. Dropping one on a conflict lost its ideas, though that design was weak. A separate fresh note was rejected because nothing in it could be checked from the agent's repo | Dropping stale results |
| A pointer to a folder, not a diff | The agent reads, runs and compares the design with its own tools, and a large diff in the message crowded out the work | The diff in the message, cut at 24,000 characters |
| A suggestion, applied by the agent's own edits | The agent may use only the ideas, written its own way | Adopt, show and undo tools |
| Include the engineers' reasoning, labelled unverified | A one-sentence summary and a large diff left the agent guessing the intent. This relaxes the old "never worker prose" rule, and the agent can check the words against the diff | Facts only |
| Deliver as soon as it's ready, as a synthetic message | Waiting for a gap made designs late. A synthetic message lands between steps of a running turn and is not mistaken for the user | Delivering at turn gaps, with a marker to filter it out |
| Limit runs per session | Every run can end in a toast and a delivery | No limit |
| The agent recommends, the user decides | Otherwise the agent might act before the user chooses | Unchanged |

## Trust and safety rules

- **Nothing in Hindsight writes to the user's project.** Designs live outside it, under
  Hindsight's own folder. Only the main agent edits the project, once the user agrees.
- **The real API key never enters a box.** A saved egress policy adds it to model calls
  only (`POST /v1/chat/completions`); boxes hold a placeholder. If a box can't get the
  policy, it's closed, and `hindsight doctor` checks that it exists. The old synthetic
  runner, `scripts/live_eval_swarm.py`, is the one exception, and refuses to run without
  an explicit flag.
- **Worker output is untrusted.** Its tests aren't accepted as proof, and test changes
  must be listed with a reason for the main agent to judge.
- **Secrets are scanned before upload**, and obvious secret files are excluded
  (`project.protect_secrets`; the evaluation turns it off, since benchmark code has
  key-like strings).
- **Boxes are closed by the run that made them.** Nothing ends boxes account-wide.
- **Never fake results.** Mocks stay in labelled unit tests, and every decision is logged
  with its reason.

## Where things live

| Area | Files |
|---|---|
| Wiring and per-turn flow | `hindsight/orchestrator.py` |
| Session events, snapshots | `hindsight/sources/`, `hindsight/snapshot.py` |
| Storage | `hindsight/store.py` (SQLite) |
| Detection | `hindsight/design_review.py`, `hindsight/session_gate.py`, `prompts/design_review.txt` |
| Workers | `hindsight/runs.py`, `hindsight/executor.py`, `hindsight/box/driver.py`, `prompts/worker_preamble_audit.txt` |
| Checks and council | `hindsight/gate/integrity.py`, `hindsight/selection.py`, `hindsight/council.py` |
| Delivery and follow-up | `hindsight/delivery.py`, `hindsight/design_folder.py`, `hindsight/event_bus.py`, `hindsight/resume.py` |
| OpenCode plugin | `plugin/hindsight/` (`hindsight_ask`, `hindsight_explore`; toasts in `gui-experimental.cjs`) |
| Worker box plugin | `hindsight/box/updates_plugin/` |
| Sail access | `hindsight/sail_client.py`, the only path to Sail |
| Model calls and keys | `hindsight/models.py` (Sail or any OpenAI-compatible provider), `hindsight/box_key.py` |
| Costs and cleanup | `hindsight/budget.py`, `hindsight/reaper.py` |

The coordinator runs on the user's machine for now, with a clean boundary so it can move
to a Sailbox. Workers keep running in their boxes, but they need the coordinator to
finish. A Sailbox coordinator would need the real key, which the key rule above must
account for.

## Default settings

| Setting | Default |
|---|---|
| Worker, final worker | `zai-org/GLM-5.3` |
| Detector, auditor | `zai-org/GLM-5.3-Flash` |
| Critics, chairman | `zai-org/GLM-5.3-Flash`, reasoning off (Kimi-K3, a different family, is no longer served) |
| Critics per run | 3 (0 turns them off) |
| Worker time limit | 5 minutes, plus 300 s for the box to finish |
| Runs per session | 3, at least 1 turn apart |
| Budget | $15 per session, $40 per day |
| Messages a design hasn't seen | `list_missed` (`retry_final` sends it back first) |
| Sleeping box lifetime | 24 hours |

## Open questions

| Question | Notes |
|---|---|
| Do small requirement changes justify six workers? | In a replay of 40 saved reviews it said yes on 19, and about 5 or 6 looked small. Left in to see what those runs produce |
| Should there be a minimum turn? | Decide from which turns produce useful designs |
| Limit repeated failed runs? | Nothing stops a run after every run has failed |
| Re-ask a final worker that replies with nothing? | It currently ends the run with nothing sent |
| Does a mid-turn delivery disrupt the turn? | Measured in the redesign evaluation |
| Is five minutes enough? | Measured in the redesign evaluation |
| Can the View button open a file? | How the desktop window opens a file isn't verified; it falls back to showing the path |
| Should the box agent stop running as root? | It still does, because images are built around root. The key policy limits the damage |

## Evaluation

No result yet shows whether designs improve the code. The current plan is
`eval/lab/PREREG_redesign_eval.md`: a ceiling check (every spec at once) and alone against
Hindsight on 10 SlopCodeBench tasks, 3 runs each, with requests on the clock. In the
benchmark the agent runs in its own box, and a small plugin there
(`hindsight/eval/inbox_plugin/`) puts designs ready during a turn into that turn.
`docs/REDESIGN_LOG.md` records each change and its setting.

## Related records

- `docs/VERIFY.md`: external API behaviour checked live.
- `docs/PAPERCUTS.md`: integration friction, logged as it happens.
- `eval/`: evaluation tasks, past reports and experiment records.
- Git history: the full reasoning behind removed designs.
