# Pre-registration: the redesign evaluation (brief steps 22–25)

Written before any of these runs. Date: 2026-11-28. Code frozen at the commit that adds
this file, on branch `redesign-fast`. A fix made during the runs is recorded, and the
runs it affects are rerun or dropped.

## Tasks and model
- The same 10 SlopCodeBench tasks as the 2026-11-04 comparison: code_search,
  etl_pipeline, file_merger, l2m, layered_config_synthesizer, log_query,
  metric_transform_lang, migrate_configs, pwd_manager, xjq. Problems from
  `gabeorlanski/scb-problems`, whose last commit (2026-10-07) is older than that run.
- Every role uses `zai-org/GLM-5.3-Flash`: the main agent, workers, judge, reviewer.
  The judge runs with reasoning off (check 3).
- OpenCode 2.2.5 in every box.
- Amended before any run, same day: workers get 15 minutes (`--worker-minutes 15`),
  not the 5-minute default. In two debug runs 9 of 10 five-minute Flash workers came
  back empty, because Flash often reasons for about 230 s before writing anything.
  The user chose 15 minutes. "Is five minutes enough" is answered from the debug runs.

## Differences from the SlopCodeBench paper
- One OpenCode conversation runs across all of a task's checkpoints, so the agent
  remembers earlier ones. The paper resets the conversation and the container at every
  checkpoint. Chosen by the user (2026-11-28) because Hindsight delivers into a
  continuing session. Scores are not directly comparable with the paper's.
- One container per run, not one per checkpoint; the code carries over in both.
- The paper's 2-hour limit is per run; the converted tasks apply it per checkpoint.
- A test run that exceeds its time limit ends the task, and later checkpoints score
  zero, following the paper's rule for a failed run.

## 1. Ceiling check (step 23)
One run per task: every checkpoint's specification in one turn, from an empty folder,
graded on the last checkpoint's tests (`--all-at-once`). Compared with the same task's
last checkpoint in the alone runs below.

Read: if building with every spec known up front does not beat building one checkpoint
at a time, then no delivery of hindsight can help on these tasks, and the main
comparison cannot show a benefit. That is reported as the result, not hidden.

## 2. Main comparison (step 24)

**Amended 2026-11-30, ~00:30, asked for by the user:** the GLM-5.3-Flash runs on Sail were
stopped (Hindsight at 25/36, alone at 31/36) because they were slow, and both setups
restarted on DeepSeek v4.1 Flash with three workers per redesign (two directions and the
open worker), 1-vCPU worker boxes and 4-vCPU agent boxes. They ran on Ornn for 45 minutes,
until its credit was nearly spent (Ornn bills cached input at about full price), and were
then resumed on Sail's DeepSeek v4.1 Flash 1017, the same model, with `--resume`: tasks
finished on Ornn are kept (alone: cfgpipe, code_search, l2m, layered_config_synthesizer,
xjq; Hindsight: none) and tasks cut off restart from round 1. Sail serves it about 4x
slower than Ornn. The GLM runs are kept, not compared with these.

**Amended 2026-11-29, before any main-comparison result:** one run of each setup on all 36
SlopCodeBench tasks, not 3 repeats on 10. The user asked why we were not running once per
task and converted the other 26. A first launch of the 3-repeat plan was stopped within
15 minutes, before any checkpoint was graded: the organization allows about 25 running
boxes, and 60 main boxes left no room for workers. Runs go five tasks at a time per setup
(`--parallel 5`), the first 10 tasks first. With one run per setup, task-level differences
can't be told from run-to-run spread; the result is read across tasks (median difference,
win/loss/tie, sign test), and the 10 tasks with a ceiling-check run are also reported
alone. The rest of this section stands.

**Fix during the run, 2026-11-29 ~04:30:** in the first Hindsight runs 4 of 5 workers per
run ran out of 15 minutes with no code; their saved sessions show single steps reasoning
5-10 minutes to the token cap with no output. Workers now run with OpenCode's
`reasoningEffort: "low"` (`models.worker_options`), which OpenCode sends as
`reasoning_effort` and Sail honors. The main agent is unchanged in both setups. The
Hindsight setup was stopped (no result had been written) and restarted on the fixed code;
its first attempt is kept as `main-hs-aborted1`. The alone setup was not affected and
kept running, so the two setups no longer start each task at the same moment.

- Two setups per task, started together: alone, and with Hindsight. 3 runs of each per
  task (`--repeats 3`), so 60 task runs.
- Requests go out on the clock (`--no-wait`, 60 s gap), as a user who doesn't wait.
- Designs ready during a turn go into that turn (the in-box inbox plugin); ones ready
  between turns go in at the next gap. The simulated user agrees to what the agent
  recommends.
- End-of-task wait: after the last checkpoint, the background may finish and the
  catch-up check may start at most one more run. The wait is capped at 45 minutes.
  The last checkpoint is scored before and after the wait. Tasks that hit the cap are
  listed.

### Outcomes, per task, Hindsight minus alone
Primary: erosion at the last checkpoint (after the wait). Also verbosity, and strict,
isolated and regression pass rates averaged over checkpoints.

Each task's difference is reported next to run-to-run variation: the spread across the
3 alone runs of the same task (and the 3 Hindsight runs). The last comparison saw
erosion differ by about .156 between two alone runs of one task. A task's difference
counts as a difference only if it is larger than both setups' spread on that task.
Across tasks: median difference, win/loss/tie and a sign test, as exploratory. Ten
tasks is small; this is not expected to settle the effect.

### Also recorded (step 25)
- Cost per run, by role.
- Per run: runs started, workers, designs delivered, how many checkpoints behind each
  was, mid-turn or between turns.
- What the agent did with each design: applied it, part of it, or not, from its reply and
  the code change after (read from the transcripts, classified by hand).
- End-of-task wait: seconds, whether capped.
- Erosion and verbosity just before and just after each late delivery.
- For earlier checkpoints, the fraction passed, so a design that broke earlier work shows.

### Questions to answer (brief)
- Is five minutes enough: share of workers cut off, the undirected worker separately and
  by checkpoint number; the main agent's measured time per checkpoint.
- Workers per run: designs per run against council time and the result.
- Does mid-turn delivery disrupt the turn: what the agent did in the steps right after.

## Exclusions
- A run with an infrastructure failure (box, provider, grader) is rerun once; if it fails
  again it is dropped and listed.
- A run where this machine slept for more than a minute is flagged and its timing not used.

## Stop rule
Total project spend stays under $550 (about $320 left at writing). Stop launching work
if the evaluation's spend reaches $250.

## Result, 2026-11-30 (DeepSeek v4.1 Flash, 36 tasks, one run per setup)

Primary, erosion at the last checkpoint: Hindsight lower on 25 of 36 tasks, higher on 11,
median difference -0.038, sign test p = 0.029 (exploratory, as planned). Differences
larger than the .156 run-to-run spread: 7 in Hindsight's favour, 3 against. Verbosity
25 / 11 (median -0.052). Strict pass rate 15 / 18 / 3 (median -0.003). Averaged over
checkpoints the differences are small (erosion 20 / 16, median -0.013). Full numbers and
caveats: [`results/2026-11-30-deepseek/`](results/2026-11-30-deepseek/README.md).

## Ceiling check on DeepSeek v4.1 Flash (added 2026-11-30, asked for by the user, before any result)

All 36 tasks, one run, every checkpoint's specification in one turn from an empty folder
(`--all-at-once`), Hindsight off, on Sail's DeepSeek v4.1 Flash 1017 with the same 4-vCPU
agent box as the main comparison. The turn's time limit is the sum of the checkpoints'
limits (capped an hour below the 12-hour box lifetime), since it does every checkpoint's
work; the GLM ceiling check used one checkpoint's limit. Graded on the last checkpoint's
tests and compared with the last checkpoint of both setups above, with the same measures
(erosion, verbosity, strict pass rate, lines) read the same way.

Result (ceiling check, 2026-11-30): all 36 tasks, none at the time limit. Against the
alone run at the last checkpoint, all at once was no cleaner (erosion 19 / 17, median
-0.003; verbosity 16 / 20) and passed slightly fewer tests (strict 11 / 22 / 3). Hindsight
against all at once: erosion and verbosity 27 / 9 (p = 0.004, exploratory). See
[`results/2026-11-30-deepseek/`](results/2026-11-30-deepseek/README.md).

## LLM judge of the final code (added 2026-11-30, asked for by the user, before any rating)

Each of the 108 final codebases (36 tasks x with Hindsight, alone, all at once; the code
recorded at the last checkpoint, which the scores above were computed on) is rated by
`openai/gpt-6.1-terra` on Ornn, blind: the judge sees the task's specification (every
checkpoint's request) and the source and tests, never the setup. Words that would reveal
it ("Hindsight", "redesign") are replaced in every setup alike. Files over 200 KB, lock
files and data files are left out; a codebase over 400 KB of source is cut at that size,
source before tests, by the same rule for all.

Ratings, 1 to 10 each: overall quality (the headline), readability, extensibility (how
easily the likely next requirements fit), modularity, simplicity (no duplication or
needless complexity), robustness (errors and edge cases), and tests. Every codebase is
rated twice, in separate calls with the files in a different order; the score is the
mean, and the agreement between the two passes is reported as the judge's own noise.

Read as SlopCodeBench's measures are: per task, setup against setup, with win/loss/tie,
median difference and a sign test, exploratory. A difference counts on a task only if it
is larger than the judge's disagreement with itself. Agreement of the judge's ratings with
erosion and verbosity is reported too. Spend stops at $15 at Ornn's list price.

Amendment, before the full rating (after a 2-codebase pilot whose ratings are discarded):
no agent wrote test files except through Hindsight (14 of 36 Hindsight codebases have
them, 41 files; none in the other two setups), so tests would mostly measure that.
The judge sees source only, without test files, and the "tests" rating is dropped; test
files are reported as counts. The cut for length rises to 600 KB, so no codebase is cut,
and the judge runs at high reasoning effort (the pilot reasoned for about 200 tokens).

Result (LLM judge, 2026-11-30, $6.96): self-agreement high (overall identical in 90% of
pairs). Hindsight vs alone, overall 11 / 6 / 19 (p = 0.33), extensibility 11 / 3 (p =
0.057); all at once rated best (vs alone: modularity 23 / 6, extensibility 20 / 2). The
judge does not reproduce the erosion result. See the results README.

Amendment, 2026-12-01, after the GPT judge's results (so exploratory, not confirmatory):
at the user's request, the same judging is repeated with Claude Opus 5.5 on Ornn
(`--judge opus`): same prompt, code, file order, effort and two passes planned, cap $50.
Ornn's credits ran out after the first pass, so the second judge is read on its first pass
only (`judge_compare.py --pass 1`), beside the GPT judge's first pass. One malformed reply
was replaced by a Claude Code subagent's rating on the identical prompt, marked as such.

Result (second judge, first pass): Hindsight vs alone, overall 14 / 3 / 19 (p = 0.013);
all at once rated best again (vs alone 19 / 2). Agrees with erosion that Hindsight beats
alone, and with the first judge that all at once is best. See the results README.

