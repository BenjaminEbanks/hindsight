"""Extracts plot data from saved run files into figures/data/*.csv. Standard library only.

Usage: python3 -I paper/figures/make_data.py [data folder, default ~/hindsight-paper-data]
Every value comes from a run file: nothing is typed by hand, and no transcript text is copied.
All runs used here are debug or stopped runs, not results.
"""
import csv
import glob
import json
import os
import shutil
import sqlite3
import statistics
import sys
import tempfile

DATA = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] != "--demo" else os.path.expanduser("~/hindsight-paper-data")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
TUNING = ["execution_server", "mvvault", "textdrop", "trajectory_api"]
R1 = os.path.join(DATA, "slop", "redesign1")


def open_store(folder):
    """Closed stores keep their data in WAL files, so copy all of them, then read the copy."""
    tmp = tempfile.mkdtemp()
    for path in glob.glob(os.path.join(folder, "events.sqlite3*")):
        shutil.copy(path, tmp)
    db = sqlite3.connect(os.path.join(tmp, "events.sqlite3"))
    db.row_factory = sqlite3.Row
    return db


def write(name, header, rows):
    with open(os.path.join(OUT, name), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    print(f"{name}: {len(rows)} rows")


def is_final(row):
    return bool(json.loads(row["budget_json"] or "{}").get("synthesis"))


def timeline():
    """Figure 1: one session, execution_server. Seconds since its first round ended."""
    db = open_store(os.path.join(R1, "hs", "execution_server"))
    result = json.load(open(os.path.join(R1, "execution_server.json")))
    turns = db.execute("select n, completed_at from turns where completed_at is not null "
                       "order by n").fetchall()
    zero = turns[0]["completed_at"] - result["rounds"][0]["agent_seconds"]
    rows = []
    for turn, rnd in zip(turns, result["rounds"]):
        end = turn["completed_at"] - zero
        rows.append(["main", f"Round {rnd['round']}", round(end - rnd["agent_seconds"]), round(end), ""])
    run = db.execute("select * from runs").fetchone()
    for e in db.execute("select * from explorations order by created_at"):
        kind = "final" if is_final(e) else "worker"
        # finished_at is when a losing worker was discarded, so use the end of its own work.
        end = db.execute("select ts from exploration_events where exploration_id=? and to_state in "
                         "('GATING','FAILED','SHOWN','READY') order by ts limit 1", (e["id"],)).fetchone()
        stop = end["ts"] if end else e["finished_at"]
        rows.append([kind, e["strategy"], round(e["created_at"] - zero), round(stop - zero),
                     e["exit_reason"] or ""])
    for m in db.execute("select step, ts, seconds from model_calls where run_id=? or step in "
                        "('design_review','design_directions') order by ts", (run["id"],)):
        if m["step"] in ("design_directions", "council_critique", "council_chairman"):
            # ts is when the call started: each critic's start plus its seconds meets the next.
            rows.append(["review", m["step"], round(m["ts"] - zero),
                         round(m["ts"] + (m["seconds"] or 0) - zero), ""])
    nudge = db.execute("select shown_at from nudges where shown_at is not null").fetchone()
    if nudge:
        rows.append(["delivery", "nudge", round(nudge["shown_at"] - zero), round(nudge["shown_at"] - zero), ""])
    write("timeline.csv", ["lane", "label", "start_s", "end_s", "state"], rows)


def latency():
    """Figure 7: how long a main-agent round takes against how long a run takes."""
    groups = {"Last trial": [os.path.join(R1, f"{t}.json") for t in TUNING]}
    groups["Stopped comparison, alone"] = glob.glob(os.path.join(DATA, "slop/pairs/alone_*/*.json"))
    groups["Stopped comparison, Hindsight"] = glob.glob(os.path.join(DATA, "slop/pairs/hs_*/*.json"))
    rows = []
    for name, files in groups.items():
        secs = []
        for path in files:
            try:
                secs += [r["agent_seconds"] for r in json.load(open(path)).get("rounds", [])
                         if r.get("agent_seconds")]
            except (ValueError, KeyError):
                pass
        rows += [[name, "round", s] for s in secs]
        print(name, "rounds", len(secs), "median", statistics.median(secs), "s")
    for t in TUNING:
        run = open_store(os.path.join(R1, "hs", t)).execute("select * from runs").fetchone()
        rows.append(["Last trial", "run", round(run["finished_at"] - run["created_at"])])
    write("latency.csv", ["group", "kind", "seconds"], rows)


def funnel():
    """Figure 8: what happened to the workers in the last trial."""
    rows = []
    for t in TUNING:
        db = open_store(os.path.join(R1, "hs", t))
        for e in db.execute("select * from explorations"):
            reason = e["exit_reason"] or ""
            how = ("time limit" if "budget_time" in reason else
                   "connection dropped" if "error" in reason else "finished")
            rows.append([t, "final" if is_final(e) else "worker", e["strategy"], e["state"], how])
    write("workers.csv", ["task", "kind", "strategy", "state", "how_it_ended"], rows)
    plans, delivered = 0, 0
    for t in TUNING:
        db = open_store(os.path.join(R1, "hs", t))
        run = db.execute("select * from runs").fetchone()
        chairman = json.loads(run["chairman_json"] or "{}")
        plans += 1 if chairman.get("directive") else 0
        delivered += 1 if run["state"] == "DELIVERED" else 0
    write("funnel_counts.csv", ["plans", "delivered"], [[plans, delivered]])


def noise():
    """Figure 10: round 1 of the stopped comparison, before Hindsight could act."""
    rows = []
    for side in ("a", "b"):
        for alone in glob.glob(os.path.join(DATA, f"slop/pairs/alone_{side}/*.json")):
            hs = alone.replace(f"alone_{side}", f"hs_{side}")
            if not os.path.exists(hs):
                continue
            ra, rh = json.load(open(alone)).get("rounds"), json.load(open(hs)).get("rounds")
            if not ra or not rh:
                continue
            sa, sh = ra[0].get("slopcode") or {}, rh[0].get("slopcode") or {}
            if None in (sa.get("erosion"), sh.get("erosion"), sa.get("verbosity"), sh.get("verbosity")):
                continue
            rows.append([os.path.basename(alone)[:-5], sa["erosion"], sh["erosion"],
                         sa["verbosity"], sh["verbosity"]])
    write("noise.csv", ["task", "erosion_a", "erosion_b", "verbosity_a", "verbosity_b"], rows)
    print("median |erosion diff|", round(statistics.median(abs(r[1] - r[2]) for r in rows), 3),
          "median |verbosity diff|", round(statistics.median(abs(r[3] - r[4]) for r in rows), 3))


def timeline_demo():
    """Figure 1: the recorded laptop demo (OpenCode desktop, DeepSeek V4.1 Flash), in seconds
    from the first message. Reads the demo coordinator's store, nothing else."""
    folder = glob.glob(os.path.expanduser("~/.hindsight/projects/hindsight-demo-*"))[0]
    db = open_store(folder)
    msgs = db.execute("SELECT id, ts FROM messages WHERE role='user' ORDER BY ts").fetchall()
    t0 = msgs[0]["ts"]
    s = lambda t: round(t - t0, 1)  # noqa: E731
    rows = []
    for n, m in enumerate(msgs, 1):
        turn = db.execute("SELECT completed_at FROM turns WHERE user_message_id=?", (m["id"],)).fetchone()
        rows.append(["main", f"Round {n}", s(m["ts"]), s(turn["completed_at"]), ""])
    for c in db.execute("SELECT step, ts, seconds, response_blob FROM model_calls ORDER BY ts"):
        if c["step"] == "design_review":
            said = "yes" if '"call_background": true' in (c["response_blob"] or "") else "no"
            rows.append(["detect", "design_review", s(c["ts"]), s(c["ts"] + c["seconds"]), said])
        else:
            rows.append(["review", c["step"], s(c["ts"]), s(c["ts"] + c["seconds"]), ""])
    for e in db.execute("SELECT id, strategy FROM explorations ORDER BY created_at"):
        ev = {r["to_state"]: r["ts"] for r in db.execute(
            "SELECT to_state, ts FROM exploration_events WHERE exploration_id=?", (e["id"],))}
        lane = "final" if e["strategy"] == "council_synthesis" else "worker"
        rows.append([lane, e["strategy"], s(ev["PENDING"]), s(ev["TESTING"]), "done"])
        if "SHOWN" in ev:
            rows.append(["delivery", "nudge", s(ev["SHOWN"]), s(ev["SHOWN"]), ""])
    write("timeline_demo.csv", ["lane", "label", "start_s", "end_s", "state"], rows)


def designs():
    """Figure 9: the eight designs scored in the last trial, tests excluded. Exploratory."""
    path = os.path.join(DATA, "designs_r1", "rows.json")
    rows = json.load(open(path))
    print("designs_r1 keys", sorted(rows[0]) if isinstance(rows, list) and rows else type(rows))
    return rows


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    if "--demo" in sys.argv:
        timeline_demo()
        sys.exit()
    timeline()
    latency()
    funnel()
    noise()
    designs()
