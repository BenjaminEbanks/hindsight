# Hindsight against an agent alone: 36 SlopCodeBench tasks, DeepSeek v4.1 Flash

Run 2026-11-29 to 2026-11-30. Plan: [`../../PREREG_redesign_eval.md`](../../PREREG_redesign_eval.md),
section 2 and its amendments.

## Setup

- One run of each setup on all 36 SlopCodeBench tasks, every round of each task.
- Every role (agent, Hindsight's reviewer, auditor, council and workers) on DeepSeek v4.1
  Flash. Both setups ran on Sail inference, apart from 5 alone tasks (cfgpipe, code_search,
  l2m, layered_config_synthesizer, xjq) that finished on Ornn before the switch: the same
  model from another provider. `rounds.csv` records the provider per task.
- Hindsight: three workers per redesign (two auditor directions and the open worker),
  15-minute worker limit, the next round sent on the clock (`--no-wait`), and a wait of up
  to 45 minutes after the last round for a running design to land.
- Boxes: 4 vCPU for the agent in both setups, 1 vCPU for workers.

## Result

Last round of each task, Hindsight minus alone (lower erosion and verbosity is better):

| Measure | Hindsight better / worse / tie | Median difference | Sign test p |
|---|---|---|---|
| Erosion (primary) | 25 / 11 / 0 | -0.038 | 0.029 |
| Verbosity | 25 / 11 / 0 | -0.052 | 0.029 |
| Strict pass rate | 15 / 18 / 3 | -0.003 | 0.73 |
| Lines of code | 19 / 17 / 0 | -86 | 0.87 |
| Erosion, mean over rounds | 20 / 16 / 0 | -0.013 | 0.62 |
| Verbosity, mean over rounds | 21 / 15 / 0 | -0.031 | 0.41 |

On the 10 tasks with a ceiling-check run: erosion 8 / 2 better/worse (median -0.082,
p = 0.11), verbosity 7 / 3, strict pass rate 5 / 4 / 1.

Against run-to-run spread, as the plan asks: erosion differed by more than 0.156 (the
spread between two alone runs of one task) on 10 tasks, 7 in Hindsight's favour and 3
against.

Redesigns: 72 started, 68 delivered, 3 ended with no design good enough to send, 1 failed
(meshctl, all three workers). 17 of about 190 workers ended with `exit_reason=error`
after doing real work, most likely an unparseable summary block; this is open.

## Reading

The plan calls the sign test exploratory, and there is one run per setup. By the last
round, Hindsight's code had lower erosion and verbosity on about two thirds of tasks,
with tests unchanged; over all rounds the difference is small, as expected if designs
land partway through and are adopted gradually. Erosion and verbosity move together, so
these are not two independent results. Most of the 25 / 11 are differences smaller than
one task's run-to-run spread. A second repeat of both setups would show whether this holds.

## All at once (ceiling check), run 2026-11-30

Every checkpoint's specification in one turn from an empty folder, Hindsight off, same
model, provider and agent box; the turn's limit was the sum of the checkpoints' limits and
none reached it. All 36 tasks, no errors, about $4 at Sail prices. Last checkpoint:

| Medians | All at once | With Hindsight | Alone, checkpoint by checkpoint |
|---|---|---|---|
| Erosion | 0.758 | 0.674 | 0.759 |
| Verbosity | 0.467 | 0.354 | 0.448 |
| Strict pass rate | 0.913 | 0.930 | 0.916 |
| Lines of code | 1806 | 2323 | 2489 |

| Pair, better / worse / tie (sign test p) | Erosion | Verbosity | Strict pass |
|---|---|---|---|
| All at once vs alone | 19 / 17 / 0 (0.87) | 16 / 20 / 0 (0.62) | 11 / 22 / 3 (0.08) |
| Hindsight vs all at once | 27 / 9 / 0 (0.004) | 27 / 9 / 0 (0.004) | 18 / 13 / 5 (0.47) |

Knowing every requirement up front did not give cleaner code with this model: all at once
matched the alone run on erosion and verbosity and passed slightly fewer tests, in less
code. So it is not a ceiling here, and Hindsight's lower erosion is not explained by it
recovering what knowing the future would give. One run of each; exploratory.
`comparison_all_at_once.txt` has the output, and `rounds.csv` the rows (setup
`all_at_once`).

## Blind LLM judge of the final code (gpt-6.1-terra on Ornn), 2026-11-30

Each of the 108 final codebases rated twice, blind, on source without tests (only
Hindsight's codebases had test files: 14 of 36). The judge agreed with itself closely
(overall rating identical in 90% of pairs, always within a point), but used a narrow band
(most ratings 3 to 5 of 10). Mean ratings (higher is better):

| | Overall | Readability | Extensibility | Modularity | Simplicity | Robustness |
|---|---|---|---|---|---|---|
| With Hindsight | 3.75 | 5.44 | 3.60 | 3.83 | 3.56 | 2.89 |
| Alone | 3.67 | 5.33 | 3.40 | 3.72 | 3.40 | 2.83 |
| All at once | 4.07 | 5.74 | 3.94 | 4.36 | 3.81 | 2.86 |

Per task, better / worse / tie on overall: Hindsight vs alone 11 / 6 / 19 (p = 0.33);
Hindsight vs all at once 6 / 13 / 17 (p = 0.17); all at once vs alone 13 / 5 / 18
(p = 0.10), with all at once clearly ahead on extensibility (20 / 2), modularity (23 / 6)
and simplicity (22 / 6).

The judge and SlopCodeBench's erosion disagree about the setups: erosion ranks Hindsight
best and all at once no better than alone; the judge ranks all at once best and Hindsight
about level with alone. Across codebases they agree only loosely (Spearman -0.35 between
the judge's overall rating and erosion; +0.01 with verbosity). `judge_ratings.csv` has
every rating with the judge's one-line strengths and weaknesses; `comparison_judge.txt`
the full comparison; `scripts/judge_code.py` and `scripts/judge_compare.py` the method.

## Second judge: Claude Opus 5.5 (on Ornn), 2026-12-01, exploratory

Added after the GPT judge's results were known, at the user's request, to see whether
another judge agrees. Same prompt, code, file order and effort ("high"); one pass only:
Ornn's credits ran out after the first pass and 12 second-pass ratings (about $21.68 at
list price). One first-pass reply (xjq, with Hindsight) was malformed JSON; that rating
comes from a Claude Code subagent (also Opus 5.5) given the identical prompt and nothing
else, and agrees with the overall score the malformed reply contained (6). On the 12
codebases rated twice, the overall rating was identical in 11.

| First pass | Overall | Readability | Extensibility | Modularity | Simplicity | Robustness |
|---|---|---|---|---|---|---|
| With Hindsight | 4.58 | 4.94 | 3.86 | 3.75 | 3.58 | 5.94 |
| Alone | 4.22 | 4.81 | 3.53 | 3.39 | 3.39 | 5.61 |
| All at once | 5.06 | 5.25 | 4.36 | 4.50 | 3.92 | 5.94 |

Per task, better / worse / tie: Hindsight vs alone, overall 14 / 3 / 19 (p = 0.013),
extensibility 13 / 3 (p = 0.021), modularity 15 / 5 (p = 0.041); Hindsight vs all at once,
overall 7 / 15 (p = 0.13), modularity 6 / 19 (p = 0.015); all at once vs alone, overall
19 / 2 (p < 0.001). The GPT judge's first pass alone gives Hindsight vs alone 5 / 4 / 27.

So this judge orders the setups all at once, then Hindsight, then alone: it agrees with
the GPT judge that all at once is best, and with erosion that Hindsight beats alone. It
tracks erosion more closely than the GPT judge (Spearman -0.62 against -0.36 on the same
first pass). The two judges correlate at +0.70 on overall per codebase and give the same
Hindsight-vs-alone verdict on 21 of 36 tasks. Not planned before the GPT results, one
pass, many comparisons: treat as exploratory. `judge_ratings_opus.csv` has every Opus
rating (a `source` column marks the subagent one); `comparison_judge_opus.txt` the full
comparison beside the GPT judge's first pass.

## Files

- `rounds.csv`: every round of every task in both setups: pass counts and rates, erosion,
  verbosity, lines of code, agent time and tokens.
- `redesigns.csv`: each Hindsight redesign, its end state and its workers.
- `comparison.txt`: the output of `compare.py` on the full run directories.
- `eval_plan.json`: tasks and round counts.

Transcripts, code and Hindsight's databases are kept outside the repository: they contain
benchmark material and whatever the agents read.
