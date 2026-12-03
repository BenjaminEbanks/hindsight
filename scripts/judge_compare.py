"""Compare the blind judge's ratings across setups (eval/lab/PREREG_redesign_eval.md).

    python scripts/judge_compare.py <ratings dir> [<rounds.csv>] [--vs <other judge's ratings dir>]
        [--pass N]   # use one pass only (a judge whose second pass is incomplete)
"""

from __future__ import annotations

import collections
import csv
import json
import math
import statistics as st
import sys
from pathlib import Path

DIMS = ["overall", "readability", "extensibility", "modularity", "simplicity", "robustness"]
SETUPS = ("hindsight", "alone", "once")
NAMES = {"hindsight": "With Hindsight", "alone": "Alone", "once": "All at once"}


def sign_p(b: int, w: int) -> float:
    n, k = b + w, min(b, w)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0


def spearman(x: list[float], y: list[float]) -> float:
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r
    rx, ry = ranks(x), ranks(y)
    mx, my = st.mean(rx), st.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return num / den if den else float("nan")


ONLY_PASS = None


def load(root: Path) -> dict:
    by = collections.defaultdict(dict)  # (task, setup) -> pass -> ratings
    for p in root.glob("*.json"):
        d = json.loads(p.read_text())
        if ONLY_PASS is None or d["pass"] == ONLY_PASS:
            by[(d["task"], d["setup"])][d["pass"]] = d["ratings"]
    return by


def versus(mean: dict, other_root: Path) -> None:
    """How far two judges agree, codebase by codebase (each the mean of its passes)."""
    other = {k: {d: st.mean(r[d] for r in v.values()) for d in DIMS}
             for k, v in load(other_root).items() if v}
    keys = sorted(k for k in mean if k in other)
    print(f"\nAgreement with the judge in {other_root.name} over {len(keys)} codebases:")
    for d in DIMS:
        a, b = [mean[k][d] for k in keys], [other[k][d] for k in keys]
        gap = st.mean(abs(x - y) for x, y in zip(a, b))
        print(f"  {d:13} Spearman {spearman(a, b):+.2f}  mean gap {gap:.2f}  "
              f"mean here {st.mean(a):.2f} there {st.mean(b):.2f}")
    # Do they pick the same winner, task by task?
    for x, y in (("hindsight", "alone"), ("hindsight", "once"), ("once", "alone")):
        tasks = sorted({t for t, _ in keys if (t, x) in other and (t, y) in other
                        and (t, x) in mean and (t, y) in mean})
        sign = lambda v: (v > 0) - (v < 0)
        same = sum(sign(mean[(t, x)]["overall"] - mean[(t, y)]["overall"])
                   == sign(other[(t, x)]["overall"] - other[(t, y)]["overall"]) for t in tasks)
        print(f"  {NAMES[x]} vs {NAMES[y]}: same verdict on overall in {same} of {len(tasks)} tasks")


def main() -> None:
    global ONLY_PASS
    args = sys.argv[1:]
    if "--pass" in args:
        i = args.index("--pass")
        ONLY_PASS = int(args[i + 1])
        args = args[:i] + args[i + 2:]
    vs = None
    if "--vs" in args:
        i = args.index("--vs")
        vs = Path(args[i + 1])
        args = args[:i] + args[i + 2:]
    sys.argv = [sys.argv[0]] + args
    root = Path(sys.argv[1])
    by = load(root)
    tasks = sorted({t for t, _ in by})
    want = 1 if ONLY_PASS else 2
    complete = [t for t in tasks if all(len(by.get((t, s), {})) == want for s in SETUPS)]
    print(f"{len(by)} codebases rated, {len(complete)} tasks with "
          f"{'pass ' + str(ONLY_PASS) if ONLY_PASS else 'both passes'} in all setups\n")

    # The judge against itself: how far its two passes on the same code differ
    # (from every codebase rated twice, even when only one pass is compared below).
    global_only, ONLY_PASS = ONLY_PASS, None
    twice = [v for v in load(root).values() if 1 in v and 2 in v]
    ONLY_PASS = global_only
    print(f"Judge's disagreement with itself (|pass 1 - pass 2|, {len(twice)} codebases):")
    noise = {}
    for d in DIMS:
        diffs = [abs(v[1][d] - v[2][d]) for v in twice]
        same = sum(x == 0 for x in diffs) / len(diffs)
        within1 = sum(x <= 1 for x in diffs) / len(diffs)
        noise[d] = st.mean(diffs)
        print(f"  {d:13} mean {st.mean(diffs):.2f}  same {same:.0%}  within 1 point {within1:.0%}")

    mean = {k: {d: st.mean(r[d] for r in v.values()) for d in DIMS} for k, v in by.items()}
    print("\nMean rating (1-10, higher is better), over "
          f"{'pass ' + str(ONLY_PASS) if ONLY_PASS else 'both passes'} and all tasks:")
    print("  " + "".join(f"{d:>14}" for d in DIMS))
    for s in SETUPS:
        print(f"  {NAMES[s]:15}" + "".join(
            f"{st.mean(mean[(t, s)][d] for t in complete):14.2f}" for d in DIMS))

    for a, b in (("hindsight", "alone"), ("hindsight", "once"), ("once", "alone")):
        print(f"\n{NAMES[a]} against {NAMES[b]}, per task (better / worse / tie, median "
              f"difference, sign test p; 'clear' = beyond the judge's own disagreement):")
        for d in DIMS:
            diff = [mean[(t, a)][d] - mean[(t, b)][d] for t in complete]
            better, worse = sum(x > 0 for x in diff), sum(x < 0 for x in diff)
            clear_b = sum(x > noise[d] for x in diff)
            clear_w = sum(x < -noise[d] for x in diff)
            print(f"  {d:13} {better:2} / {worse:2} / {len(diff) - better - worse:2}  "
                  f"median {st.median(diff):+.2f}  p {sign_p(better, worse):.3f}  "
                  f"clear {clear_b} / {clear_w}")

    if len(sys.argv) > 2:
        rows = list(csv.DictReader(open(sys.argv[2])))
        last = {}
        for r in rows:
            k = (r["task"], {"all_at_once": "once"}.get(r["setup"], r["setup"]))
            if k not in last or int(r["round"]) > int(last[k]["round"]):
                last[k] = r
        keys = [k for k in mean if k in last]
        print(f"\nAgreement with SlopCodeBench's scores over {len(keys)} codebases "
              "(Spearman; negative means the judge rates lower-erosion code higher):")
        for m in ("erosion", "verbosity", "strict_pass_rate"):
            x = [float(last[k][m]) for k in keys]
            print(f"  overall vs {m:17} {spearman([mean[k]['overall'] for k in keys], x):+.2f}")

    if vs:
        versus(mean, vs)


if __name__ == "__main__":
    main()
