import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _pilot():
    spec = importlib.util.spec_from_file_location("evocode_pilot", ROOT / "scripts/evocode_pilot.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("evocode_pilot", mod)
    spec.loader.exec_module(mod)
    return mod


def test_only_complete_error_free_tasks_count_as_finished(tmp_path):
    P = _pilot()
    def write(name, **r):
        (tmp_path / f"{name}.json").write_text(json.dumps(r))
        return tmp_path / f"{name}.json"
    done = write("a", wall_seconds=5, error="", summary={"rounds_run": 3, "rounds_total": 3})
    errored = write("b", wall_seconds=5, error="boom", summary={"rounds_run": 1, "rounds_total": 3})
    running = write("c", error="", summary={"rounds_run": 1, "rounds_total": 3})
    short = write("d", wall_seconds=5, error=" | ", summary={"rounds_run": 2, "rounds_total": 3})
    assert P.finished_cleanly(done)
    assert not any(P.finished_cleanly(p) for p in (errored, running, short, tmp_path / "x.json"))
