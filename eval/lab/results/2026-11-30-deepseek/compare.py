"""Hindsight vs alone on the DeepSeek eval: last-round and all-round measures, per task and overall."""
import json, os, sys, math, statistics as st, sqlite3, glob
S = sys.argv[1]; HS, AL = f"{S}/eval/ds-hs", f"{S}/eval/ds-alone"
CEIL = ["code_search","etl_pipeline","file_merger","l2m","layered_config_synthesizer","log_query",
        "metric_transform_lang","migrate_configs","pwd_manager","xjq"]
def load(d, t):
    p = f"{d}/{t}.json"
    if not os.path.exists(p): return None
    r = json.load(open(p)); s = r.get("summary") or {}
    if "wall_seconds" not in r or s.get("rounds_run") != s.get("rounds_total"): return None
    return r
def last(r):
    x = r["rounds"][-1]; sc = x.get("slopcode") or {}
    return {"strict": sc.get("strict_pass_rate"), "erosion": sc.get("erosion"), "verbosity": sc.get("verbosity"),
            "loc": sc.get("loc_product"), "regression": sc.get("regression_pass_rate")}
def mean_rounds(r, k):
    v = [(x.get("slopcode") or {}).get(k) for x in r["rounds"]]; v = [a for a in v if a is not None]
    return sum(v) / len(v) if v else None
def sign_p(w, l):
    n = w + l
    if n == 0: return 1.0
    k = min(w, l); p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)
plan = json.load(open(f"{HS}/eval_plan.json")); tasks = plan["tasks"]
pairs = {t: (load(HS, t), load(AL, t)) for t in tasks}
done = {t: p for t, p in pairs.items() if p[0] and p[1]}
print(f"tasks with both setups complete: {len(done)} of {len(tasks)}")
print(f"missing: hs {[t for t,p in pairs.items() if not p[0]]}\n         alone {[t for t,p in pairs.items() if not p[1]]}")
measures = [("strict", "last", True), ("erosion", "last", False), ("verbosity", "last", False), ("loc", "last", False),
            ("strict", "mean", True), ("erosion", "mean", False), ("verbosity", "mean", False)]
def table(subset, label):
    print(f"\n== {label} ({len(subset)} tasks) ==")
    print(f"{'measure':22} {'median hs':>10} {'median alone':>12} {'median diff':>11}  hs better/worse/tie  sign p")
    for k, how, higher in measures:
        diffs = []; hv = []; av = []
        for t in subset:
            h, a = done[t]
            x = last(h)[k] if how == "last" else mean_rounds(h, k)
            y = last(a)[k] if how == "last" else mean_rounds(a, k)
            if x is None or y is None: continue
            hv.append(x); av.append(y); diffs.append(x - y)
        if not diffs: continue
        better = sum((d > 1e-9) if higher else (d < -1e-9) for d in diffs)
        worse = sum((d < -1e-9) if higher else (d > 1e-9) for d in diffs)
        tie = len(diffs) - better - worse
        print(f"{k+' ('+how+')':22} {st.median(hv):10.3f} {st.median(av):12.3f} {st.median(diffs):+11.3f}  {better:>6}/{worse}/{tie:<6}  {sign_p(better, worse):.3f}")
table(sorted(done), "all tasks")
table([t for t in sorted(done) if t in CEIL], "the 10 ceiling-check tasks")
print("\nper task, last round (hs vs alone): strict, erosion, verbosity, lines")
for t in sorted(done):
    h, a = last(done[t][0]), last(done[t][1])
    print(f"  {t:28} {h['strict']:.2f}/{a['strict']:.2f}  {h['erosion']:.2f}/{a['erosion']:.2f}  {h['verbosity']:.2f}/{a['verbosity']:.2f}  {h['loc']}/{a['loc']}")
runs = {}; deliveries = 0
for db in glob.glob(f"{HS}/hs/*/events.sqlite3"):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    for s, n in c.execute("select state, count(*) from runs group by state"): runs[s] = runs.get(s, 0) + n
print("\nredesign runs by end state:", runs)
errs = {t: (pairs[t][0] or {}).get("error") for t in tasks if pairs[t][0] and (pairs[t][0] or {}).get("error")}
print("hs task errors:", errs or "none")
