"""What a finished design becomes: a folder outside the project, and what the final
worker is given to start from.

The folder is <hindsight_dir>/designs/<design id>/, holding the complete code and
REPORT.md. It must not be inside the project, or the main agent's searches would find
two copies of everything and the snapshotter would upload the design to the next run.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Optional

from .snapshot import Snapshotter
from .store import Store, built_on_key, start_message_key

REPORT_NAME = "REPORT.md"


def design_dir(hindsight_dir: Path, design_id: str) -> Path:
    """Through any link, so the path given to the agent is one it can open even when
    the Hindsight folder is private (the coordinator as its own user links designs/
    to a folder the agent can read)."""
    return (Path(hindsight_dir) / "designs").resolve() / design_id


def materialize(snapshotter: Snapshotter, base_commit: str, patch: str, dest: Path) -> None:
    """The code a design describes: its starting snapshot with its patch applied."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        tarball = Path(tmp) / "base.tar.gz"
        snapshotter.export_tarball(base_commit, tarball, secret_scan=False)
        with tarfile.open(tarball) as tar:
            tar.extractall(dest, filter="data")
        if patch.strip():
            patch_file = Path(tmp) / "design.diff"
            patch_file.write_text(patch)
            r = subprocess.run(["git", "apply", "--whitespace=nowarn", str(patch_file)],
                               cwd=dest, capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"the design did not apply: {r.stderr[-300:]}")


def _fmt_seconds(s: Optional[float]) -> str:
    return "?" if s is None else (f"{s / 60:.1f} min" if s >= 90 else f"{s:.0f} s")


def stage_times(store: Store, run_id: str) -> list[tuple[str, Optional[float]]]:
    """How long each stage of a run took, from the recorded times."""
    run = store.get_run(run_id)
    if run is None:
        return []
    explorations = list(store.run_explorations(run_id))
    finals = [e for e in explorations if json.loads(e["budget_json"] or "{}").get("synthesis")]
    workers = [e for e in explorations if e not in finals]

    def span(rows) -> Optional[float]:
        starts = [r["created_at"] for r in rows if r["created_at"]]
        ends = [r["finished_at"] for r in rows if r["finished_at"]]
        return (max(ends) - min(starts)) if starts and ends else None

    calls = store._query(
        "SELECT MIN(ts) AS a, MAX(ts + seconds) AS b FROM model_calls WHERE run_id=? "
        "AND step LIKE 'council%' AND seconds >= 0", (run_id,))
    council = (calls[0]["b"] - calls[0]["a"]) if calls and calls[0]["a"] else None
    first_final = min((e["created_at"] for e in finals if e["created_at"]), default=None)
    return [
        ("workers (first start to last finish)", span(workers)),
        ("council", council),
        ("final worker", span(finals)),
        ("whole run, start to final worker's finish",
         (max((e["finished_at"] or 0) for e in finals) - run["created_at"])
         if finals and run["created_at"] and all(e["finished_at"] for e in finals) else None),
        ("start to final worker launch",
         (first_final - run["created_at"]) if first_final and run["created_at"] else None),
    ]


def coordinator_facts(store: Store, run_id: str, exploration_id: str,
                      first_snapshot: Optional[str]) -> str:
    """What the coordinator knows for certain, appended under the worker's account."""
    base = store.kv_get(built_on_key(exploration_id)) or "?"
    origin = ("the session's starting code" if base == first_snapshot
              else "the code when the change was asked for")
    unseen = store.messages_unseen_by(exploration_id)
    lines = ["", "---", "", "## From the coordinator (recorded, not the worker's account)", "",
             f"- Starting code: snapshot `{base[:12]}`, {origin}.",
             f"- Messages the worker was given at its start: up to message row "
             f"{store.kv_get(start_message_key(exploration_id)) or '?'}."]
    if unseen:
        lines.append(f"- Messages this design does not account for ({len(unseen)}):")
        lines += [f"  - {m['text'][:300]}" for m in unseen]
    else:
        lines.append("- Every message the user sent is accounted for.")
    lines.append("- Time per stage:")
    lines += [f"  - {name}: {_fmt_seconds(s)}" for name, s in stage_times(store, run_id)]
    lines.append(f"- Written {time.strftime('%Y-%m-%d %H:%M:%S')}.")
    return "\n".join(lines) + "\n"


def write_design_folder(store: Store, snapshotter: Snapshotter, hindsight_dir: Path,
                        run_id: str, proposal: dict, report: str) -> Path:
    """The finished design's folder: the complete code and REPORT.md."""
    ex_id = proposal["exploration_id"]
    base = store.kv_get(built_on_key(ex_id))
    if not base:
        raise RuntimeError("the design has no recorded starting code")
    root = design_dir(hindsight_dir, proposal["id"])
    materialize(snapshotter, base, proposal.get("patch") or "", root / "code")
    run = store.get_run(run_id)
    first = store.first_pre_snapshot(run["session_id"]) if run is not None else None
    account = report.strip() or "(The final worker wrote no report.)"
    (root / REPORT_NAME).write_text(
        "# Design report\n\n## The final worker's own account\n\n" + account + "\n"
        + coordinator_facts(store, run_id, ex_id, first))
    (root / "design.diff").write_text(proposal.get("patch") or "")
    return root
