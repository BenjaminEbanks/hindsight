"""Steps 14-15: the delivered design becomes a folder outside the project."""
import subprocess

from hindsight.config import HindsightConfig
from hindsight.design_folder import REPORT_NAME, write_design_folder
from hindsight.snapshot import Snapshotter
from hindsight.store import Store, built_on_key, start_message_key


def _patch(repo, old, new_text):
    (repo / "app.py").write_text(new_text)
    out = subprocess.run(["git", "diff"], cwd=repo, capture_output=True, text=True).stdout
    (repo / "app.py").write_text(old)
    return out


def test_folder_holds_the_complete_code_and_both_accounts(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "a"],
                   cwd=repo, check=True)
    patch = _patch(repo, "x = 1\n", "x = 2\n")
    cfg = HindsightConfig(project_dir=repo, hindsight_home=tmp_path / "hs")
    store = Store(cfg.db_path)
    snap = Snapshotter(repo, cfg.snapshot_repo, [])
    base = snap.snapshot("s1", 1, "pre").commit
    store.start_turn("s1", 1, "m1", base)
    run_id = store.create_run("s1", 0, ["T1"])
    ex_id = store.create_exploration(session_id="s1", strategy="council_synthesis",
                                     harness="opencode", base_turn_id="t1", ledger_version=0,
                                     budget={"synthesis": True}, run_id=run_id)
    store.kv_set(built_on_key(ex_id), base)
    store.kv_set(start_message_key(ex_id), "0")
    folder = write_design_folder(store, snap, cfg.hindsight_dir, run_id,
                                 {"id": "p-1", "exploration_id": ex_id, "patch": patch},
                                 "I built x = 2.")
    assert folder == cfg.hindsight_dir / "designs" / "p-1"
    assert not str(folder).startswith(str(repo))  # outside the project
    assert (folder / "code" / "app.py").read_text() == "x = 2\n"
    assert (repo / "app.py").read_text() == "x = 1\n"  # the project is untouched
    report = (folder / REPORT_NAME).read_text()
    assert "The final worker's own account" in report and "I built x = 2." in report
    assert "From the coordinator" in report and "the session's starting code" in report
    assert "Time per stage" in report
