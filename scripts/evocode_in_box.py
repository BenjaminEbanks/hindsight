"""EvoCode tasks with everything on the main agent's box, as in real use.

The main agent is OpenCode, running as the box user `oc` behind a long-running
`opencode serve`. Each user message is one `opencode run --server` turn. With
Hindsight on, the coordinator runs in the same box as the user `hindsight`, which alone
can read the Sail key (0600 in a 0711 home; `oc` has no sudo), and OpenCode loads the
real Hindsight plugin, so designs, toasts and `hindsight_ask` work as they do on a
laptop. This machine only sends the task's messages, waits for the coordinator to go
quiet, replies to a delivered design as the user, and grades.

Alone runs use the same agent setup, so the two arms differ only in Hindsight.
"""

from __future__ import annotations

import json
import os
import secrets
import shlex
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

import evocode_pilot as P

from hindsight.eval.episode import SIMULATED_CONSENT
from hindsight.sail_client import SailClient

ROOT = Path(__file__).resolve().parents[1]
OC_USER = "oc"
HS_USER = "hindsight"
OC_HOME = f"/home/{OC_USER}"
HS_HOME = f"/home/{HS_USER}"
OC_PORT = 4096
HS_PORT = 8787
# The read-only dashboard, on the box's localhost only. To watch from a laptop:
# `sail box ssh enable <box id>` (a private box takes only its creator's
# certificate), then `ssh -N -L 8790:127.0.0.1:8790 <name>.sail`.
DASHBOARD_PORT = 8790
# Readable by the agent: delivered designs only. The rest of the coordinator's data
# stays in its private home.
DESIGNS_DIR = "/var/lib/hindsight-designs"
QUIET_POLL_SECONDS = 20


# ----------------------------------------------------------------- box setup


def make_agent_user(client: SailClient, box_id: str, model: str) -> str:
    """The agent's own user, its OpenCode config and a running server. Returns the
    server's password (not a credential for anything but this server)."""
    P.sh(client, box_id,
         f"id {OC_USER} >/dev/null 2>&1 || useradd -m -s /bin/bash {OC_USER}; "
         f"mkdir -p {OC_HOME}/.config/opencode /work && chmod 755 /work")
    client.write_files(box_id, {f"{OC_HOME}/.config/opencode/opencode.json":
                                P.opencode_config(model)})
    give_app_to_agent(client, box_id)
    return secrets.token_urlsafe(18)


def give_app_to_agent(client: SailClient, box_id: str) -> None:
    """The grader hands /app to another user; the agent needs it back."""
    P.sh(client, box_id, f"chown -R {OC_USER}:{OC_USER} /app {OC_HOME}", timeout=300)


def _as_agent(cmd: str, password: str) -> str:
    debug = " HINDSIGHT_DEBUG=1" if os.environ.get("HS_PLUGIN_DEBUG") else ""
    env = (f"cd /app && export PWD=/app HOME={OC_HOME} "
           f"SAIL_API_KEY={P.BOX_KEY_PLACEHOLDER} OPENCODE_PASSWORD={password}{debug} && ")
    return f"su {OC_USER} -c {shlex.quote(env + cmd)}"


def start_agent_server(client: SailClient, box_id: str, password: str) -> None:
    P.sh(client, box_id, _as_agent(
        f"nohup {P.OPENCODE} serve --hostname 127.0.0.1 --port {OC_PORT} "
        "> /tmp/opencode-serve.log 2>&1 &", password))
    for _ in range(60):
        r = P.sh(client, box_id, "grep -c 'server listening' /tmp/opencode-serve.log "
                                 "2>/dev/null || true")
        if (r.stdout or "").strip() not in ("", "0"):
            return
        time.sleep(3)
    log = P.sh(client, box_id, "tail -c 800 /tmp/opencode-serve.log").stdout
    raise RuntimeError(f"opencode serve did not start: {log}")


def turn_command(session: str, model: str, limit: float, password: str) -> str:
    """One user message as a turn of the server's session, read from /work/prompt.md.

    Piped in on stdin: given as an argument, `opencode run` stores the message
    wrapped in quote marks (seen with --server and --standalone alike)."""
    run = (f"cat /work/prompt.md | timeout {int(limit)} {P.OPENCODE} run "
           f"--server http://127.0.0.1:{OC_PORT} "
           f"--session {session} --auto --format json --model {model}")
    return f"{_as_agent(run, password)} > /work/out.jsonl 2> /work/err.txt"


def _coordinator_source() -> str:
    """The coordinator's code as it is here, for installing in the box."""
    with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tf:
        path = tf.name
    with tarfile.open(path, "w:gz") as tar:
        for name in ("hindsight", "pyproject.toml", "README.md"):
            tar.add(ROOT / name, arcname=name,
                    filter=lambda m: None if "__pycache__" in m.name else m)
    return path


def coordinator_config(task_dir: Path, bare_model: str, *, worker_minutes: float,
                       settle_seconds: float, force_review_at_turn: int = 0) -> str:
    """What the laptop episode set (scripts/evocode_pilot.py: configure and the
    episode overrides), as the coordinator's config file."""
    models = {role: bare_model for role in P.HINDSIGHT_ROLES}
    lines = [
        f'hindsight_home = "{HS_HOME}/hs"',
        "[project]",
        f'dockerfile = "{HS_HOME}/env/Dockerfile"',
        'repo_alias = "/app"',
        "protect_secrets = false",
        # The laptop episode's Task has no test command (the hidden tests grade).
        'test_command = ""',
        "[models]",
        f'box_key_placeholder = "{P.BOX_KEY_PLACEHOLDER}"',
        *[f'{role} = "{name}"' for role, name in models.items()],
        "[budget]",
        "per_session_usd = 30.0",
        "per_day_usd = 1000.0",
        "[explore]",
        f"worker_wall_clock_minutes = {worker_minutes}",
        "[experiments]",
        f"settle_seconds = {settle_seconds}",
        f"ignored_user_messages = [{json.dumps(SIMULATED_CONSENT)}]",
        f"force_review_at_turn = {int(force_review_at_turn)}",
    ]
    return "\n".join(lines) + "\n"


def start_coordinator(client: SailClient, box_id: str, task_dir: Path, bare_model: str,
                      *, worker_minutes: float, settle_seconds: float = 3.0,
                      opencode_password: str = "", force_review_at_turn: int = 0) -> None:
    """The coordinator as its own user, holding the key nobody else in the box can
    read, plus the real plugin in the agent's OpenCode."""
    P.sh(client, box_id,
         f"id {HS_USER} >/dev/null 2>&1 || useradd -m -s /bin/bash {HS_USER}; "
         f"chmod 711 {HS_HOME}; install -d -m 700 -o {HS_USER} {HS_HOME}/hs; "
         f"install -d -m 755 -o {HS_USER} {DESIGNS_DIR}; "
         f"ln -sfn {DESIGNS_DIR} {HS_HOME}/hs/designs; chown -h {HS_USER} {HS_HOME}/hs/designs")
    src = _coordinator_source()
    try:
        client.upload_file(box_id, src, "/tmp/hs-src.tar.gz")
    finally:
        os.unlink(src)
    P.sh(client, box_id,
         "rm -rf /opt/hindsight-src && mkdir -p /opt/hindsight-src && "
         "tar -xzf /tmp/hs-src.tar.gz -C /opt/hindsight-src && rm /tmp/hs-src.tar.gz")
    r = P.sh(client, box_id, f"su {HS_USER} -c 'python3 -m venv {HS_HOME}/venv && "
                             f"{HS_HOME}/venv/bin/pip install -q /opt/hindsight-src' 2>&1 "
                             "| tail -5", timeout=1200)
    if r.exit_code != 0:
        raise RuntimeError(f"coordinator install failed: {(r.stdout or '')[-600:]}")
    # The worker image is built from the task's Dockerfile.
    P.upload_dir(client, box_id, task_dir / "environment", f"{HS_HOME}/env")
    P.sh(client, box_id, f"chown -R {HS_USER}:{HS_USER} {HS_HOME}/env")
    client.write_files(box_id, {f"{HS_HOME}/hs.toml": coordinator_config(
        task_dir, bare_model, worker_minutes=worker_minutes,
        settle_seconds=settle_seconds, force_review_at_turn=force_review_at_turn)})
    # The key: written where only root can look, then moved with its mode set, so it
    # is never readable by anyone else, even for a moment.
    P.sh(client, box_id, "install -d -m 700 /root/hs-secret")
    client.write_files(box_id, {"/root/hs-secret/key": os.environ["SAIL_API_KEY"]})
    P.sh(client, box_id,
         f"install -m 600 -o {HS_USER} -g {HS_USER} /root/hs-secret/key {HS_HOME}/.sail-key"
         f" && rm -rf /root/hs-secret && chown {HS_USER} {HS_HOME}/hs.toml "
         f"&& chmod 600 {HS_HOME}/hs.toml")
    # Snapshots read /app, which the agent owns.
    P.sh(client, box_id, f"su {HS_USER} -c 'git config --global --add safe.directory \"*\"'")
    # The dashboard lists OpenCode's own sessions too.
    start = (f"cd {HS_HOME} && umask 022 && SAIL_API_KEY=$(cat {HS_HOME}/.sail-key) "
             f"HINDSIGHT_OPENCODE_URL=http://127.0.0.1:{OC_PORT} "
             f"HINDSIGHT_OPENCODE_PASSWORD={opencode_password} "
             f"nohup {HS_HOME}/venv/bin/python -c "
             f"'import logging, sys; logging.basicConfig(level=logging.INFO, "
             f"format=\"%(asctime)s %(name)s %(levelname)s %(message)s\"); "
             f"from hindsight.cli import app; sys.argv[0] = \"hindsight\"; app()' up --project-dir /app "
             f"--config {HS_HOME}/hs.toml --port {HS_PORT} --dashboard-port {DASHBOARD_PORT} "
             f"> {HS_HOME}/coordinator.log 2>&1 &")
    P.sh(client, box_id, f"su {HS_USER} -c {shlex.quote(start)}")
    for _ in range(60):
        if coordinator_get(client, box_id, "/status", check=False) is not None:
            break
        time.sleep(3)
    else:
        log = P.sh(client, box_id, f"tail -c 1500 {HS_HOME}/coordinator.log").stdout
        raise RuntimeError(f"coordinator did not start: {log}")
    plugin = (ROOT / "plugin" / "hindsight" / "index.ts").read_text()
    client.write_files(box_id, {
        f"{OC_HOME}/.config/opencode/plugins/hindsight/index.ts": plugin})
    P.sh(client, box_id, f"chown -R {OC_USER}:{OC_USER} {OC_HOME}")


def coordinator_get(client: SailClient, box_id: str, path: str, check: bool = True):
    r = P.sh(client, box_id, f"curl -s -m 20 http://127.0.0.1:{HS_PORT}{path}", timeout=60)
    try:
        return json.loads(r.stdout or "")
    except ValueError:
        if check:
            raise RuntimeError(f"coordinator {path}: {(r.stdout or r.stderr or '')[:300]}")
        return None


def session_busy(client: SailClient, box_id: str, session: str, password: str) -> bool:
    """Whether OpenCode is mid-turn in the session, e.g. on a design it was handed.
    The session list carries when it last went busy and idle."""
    r = P.sh(client, box_id, f"curl -s -m 20 -u opencode:{password} "
                             f"http://127.0.0.1:{OC_PORT}/api/session", timeout=60)
    try:
        rows = json.loads(r.stdout or "")["data"]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"opencode session list: {(r.stdout or '')[:300]}") from e
    for row in rows:
        if row.get("id") == session:
            t = row.get("time") or {}
            return (t.get("busy") or 0) > (t.get("idle") or 0)
    return False  # not created yet


# ----------------------------------------------------------------- the task


class InBoxAgent:
    """Sends the task's messages to OpenCode in the box and grades each round, like
    evocode_pilot.BoxAgent, without a coordinator on this machine."""

    def __init__(self, client, box_id, task_dir, cfg, numbers, session, model, raw_dir,
                 result, out, spend, password):
        self.client, self.box_id, self.task_dir, self.cfg = client, box_id, task_dir, cfg
        self.numbers, self.session, self.model = numbers, session, model
        self.raw_dir, self.result, self.out, self.spend = raw_dir, result, out, spend
        self.password = password
        self.chain = {s["step"]: s.get("change_types", [])
                      for s in cfg["metadata"]["requirement_chain"]["steps"]}
        self.last_round = None
        self.designs_applied = 0
        self.extra = 0

    def _turn(self, message: str, label: str) -> dict:
        if self.spend.over():
            raise RuntimeError(f"stopped: spend limit ${self.spend.limit} reached")
        self.wait_idle()
        limit = float(self.cfg["agent"]["timeout_sec"])
        row = P.send_turn(self.client, self.box_id, message, label, self.session,
                          self.model, limit, self.raw_dir,
                          command=turn_command(self.session, self.model, limit,
                                               self.password))
        self.spend.add(row["tokens"], P.usd_rates(self.model))
        return row

    def wait_idle(self, limit: float = 3600) -> None:
        """A design can start a turn by itself; the next message waits for it."""
        deadline = time.time() + limit
        while session_busy(self.client, self.box_id, self.session, self.password):
            if time.time() > deadline:
                raise TimeoutError("the agent stayed busy for an hour")
            time.sleep(10)

    def round(self, n: int) -> None:
        message = (self.task_dir / "steps" / f"round-{n}" / "instruction.md").read_text()
        row = self._turn(message, f"round-{n}")
        verifier_limit = float(self.cfg["verifier"]["timeout_sec"])
        self.last_round = n
        row.update(round=n, change_types=self.chain.get(f"round-{n}", []),
                   code=P.record_code(self.client, self.box_id, n))
        row.update(P.grade(self.client, self.box_id, self.task_dir, n, verifier_limit,
                           self.raw_dir / f"round-{n}-verify.log"))
        give_app_to_agent(self.client, self.box_id)
        self.result["rounds"].append(row)
        print(f"{self.result['task']} round {n}: {'pass' if row['passed'] else 'FAIL'} "
              f"{row.get('cases_passed')}/{row.get('cases_total')}", flush=True)
        P.write_result(self.out, self.result, self.numbers)

    def consent(self, delivery: dict) -> None:
        """The agent recommends and waits for the user; the user says go ahead."""
        self.extra += 1
        row = self._turn(SIMULATED_CONSENT, f"hindsight-{self.extra}")
        row.update(kind="consent", after_round=self.last_round,
                   delivery=delivery.get("id"), design=delivery.get("proposal_id"))
        if self.last_round:
            self.designs_applied += 1
            verifier_limit = float(self.cfg["verifier"]["timeout_sec"])
            row["code"] = P.record_code(self.client, self.box_id, self.last_round,
                                        f"after-design-{self.designs_applied}")
            row["grade_after"] = P.grade(self.client, self.box_id, self.task_dir,
                                         self.last_round, verifier_limit)
            give_app_to_agent(self.client, self.box_id)
        self.result["hindsight_turns"].append(row)
        print(f"{self.result['task']} consent after round {self.last_round}", flush=True)
        P.write_result(self.out, self.result, self.numbers)


def answer_deliveries(agent: InBoxAgent, handled: set[str]) -> int:
    """Every design the plugin handed the agent gets the user's reply, once the agent
    has finished with it. Returns how many were answered."""
    rows = coordinator_get(agent.client, agent.box_id,
                           f"/sessions/{agent.session}/deliveries")["deliveries"]
    n = 0
    for d in rows:
        if d["id"] in handled or not d.get("agent_sent_at"):
            continue
        handled.add(d["id"])
        agent.wait_idle()
        agent.consent(d)
        n += 1
    return n


def wait_quiet(agent: InBoxAgent, handled: set[str], limit: float) -> bool:
    """Until the coordinator has nothing left that could send a design, answering
    designs as they arrive. False when the limit was hit."""
    deadline = time.time() + limit
    while time.time() < deadline:
        answer_deliveries(agent, handled)
        state = coordinator_get(agent.client, agent.box_id,
                                f"/sessions/{agent.session}/quiet")
        if state["quiet"]:
            # Anything released in the last poll still gets its reply.
            answer_deliveries(agent, handled)
            return True
        time.sleep(QUIET_POLL_SECONDS)
    return False


def save_session(client: SailClient, box_id: str, session: str, password: str,
                 dest: Path) -> None:
    """The agent's whole OpenCode session (every message, tool call and synthetic
    message from Hindsight) and the plugin's log, before the box goes."""
    r = P.sh(client, box_id, f"curl -s -m 60 -u opencode:{password} "
                             f"http://127.0.0.1:{OC_PORT}/api/session/{session}/message",
             timeout=120)
    (dest / "opencode-session.json").write_text(r.stdout or "")
    log = P.sh(client, box_id, f"cat {OC_HOME}/.hindsight/plugin.log 2>/dev/null; true")
    if log.stdout:
        (dest / "plugin.log").write_text(log.stdout)


def collect_coordinator(client: SailClient, box_id: str, dest: Path) -> list[str]:
    """The coordinator's database, designs and log, and the worker boxes it used."""
    dest.mkdir(parents=True, exist_ok=True)
    # The live database keeps recent writes in its WAL file, so copy it with
    # SQLite's backup (as the user that owns it) instead of tarring the file.
    backup = ("import sqlite3; s = sqlite3.connect('hs/events.sqlite3'); "
              "d = sqlite3.connect('events-copy.sqlite3'); s.backup(d); d.close(); s.close()")
    P.sh(client, box_id,
         f"cd {HS_HOME} && rm -f events-copy.sqlite3 && "
         f"su {HS_USER} -c \"cd {HS_HOME} && {HS_HOME}/venv/bin/python -c \\\"{backup}\\\"\" && "
         f"mkdir -p /work/hs-out/hs && cp events-copy.sqlite3 /work/hs-out/hs/events.sqlite3 && "
         f"cp -r hs/blobs /work/hs-out/hs/ 2>/dev/null; cp coordinator.log /work/hs-out/; "
         f"cp -r /var/lib/hindsight-designs /work/hs-out/ 2>/dev/null; "
         f"tar -czf /work/hs.tar.gz -C /work/hs-out . && rm -rf /work/hs-out", timeout=600)
    local = dest / "coordinator.tar.gz"
    client.download_file(box_id, "/work/hs.tar.gz", str(local))
    P.sh(client, box_id, "rm -f /work/hs.tar.gz")
    with tarfile.open(local) as tar:
        tar.extractall(dest, filter="data")
    import sqlite3
    db = dest / "hs" / "events.sqlite3"
    if not db.exists():
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return [r[0] for r in con.execute(
            "SELECT box_id FROM explorations WHERE box_id IS NOT NULL")]
    finally:
        con.close()


def run_task_in_box(client: SailClient, task_dir: Path, *, model: str, out: Path,
                    max_rounds: int | None, spend, hindsight: bool, gap: float = 60.0,
                    wait_for_run: bool = True, final_wait_minutes: float = 45.0,
                    worker_minutes: float = 15.0, force_review_at_turn: int = 0) -> dict:
    cfg = P.task_config(task_dir)
    name = cfg["metadata"]["name"]
    numbers = P.round_numbers(task_dir)[:max_rounds]
    raw_dir = out / "raw" / name
    raw_dir.mkdir(parents=True, exist_ok=True)
    result = {"task": name, "mode": "hindsight-in-box" if hindsight else "alone-in-box",
              "model": model, "rounds": [], "hindsight_turns": [], "error": "",
              "holds": []}
    bare = model.split("/", 1)[1] if model.startswith("sail-research/") else model
    box = None
    t0 = time.time()
    worker_boxes: list[str] = []
    password = session = ""
    try:
        box = client.create_box(f"evocode-{name}"[:50], image=P.build_image(task_dir),
                                max_lifetime_seconds=P.BOX_LIFETIME,
                                size=client.main_box_size)
        result["build_seconds"] = round(time.time() - t0)
        P.prepare_box(client, box.id)
        P.check_opencode(client, box.id)
        password = make_agent_user(client, box.id, model)
        if hindsight:
            start_coordinator(client, box.id, task_dir, bare, worker_minutes=worker_minutes,
                              opencode_password=password,
                              force_review_at_turn=force_review_at_turn)
            if force_review_at_turn:
                result["forced_review_turn"] = force_review_at_turn
            result["box_id"] = box.id
            print(f"{name}: dashboard: `sail box ssh enable {box.id}`, then "
                  f"`ssh -N -L {DASHBOARD_PORT}:127.0.0.1:{DASHBOARD_PORT} <name>.sail` and "
                  f"open http://localhost:{DASHBOARD_PORT}", flush=True)
        start_agent_server(client, box.id, password)
        session = f"ses-evocode-{uuid.uuid4().hex[:10]}"
        result["session"] = session
        agent = InBoxAgent(client, box.id, task_dir, cfg, numbers, session, model, raw_dir,
                           result, out, spend, password)
        handled: set[str] = set()
        for n in numbers:
            agent.round(n)
            if not hindsight:
                continue
            # The next request comes on a clock, as a real user's would...
            time.sleep(gap)
            answer_deliveries(agent, handled)
            # ...except that it waits for a run in flight, to test whether a design
            # helps when it arrives in time. Each hold is recorded.
            state = coordinator_get(client, box.id, f"/sessions/{session}/quiet")
            if wait_for_run and not state["quiet"]:
                started = time.time()
                wait_quiet(agent, handled, final_wait_minutes * 60)
                result["holds"].append({"after_round": n, "why": state["why"],
                                        "held_seconds": round(time.time() - started)})
        if hindsight:
            started = time.time()
            quiet = wait_quiet(agent, handled, final_wait_minutes * 60)
            result["final_wait"] = {"seconds": round(time.time() - started),
                                    "capped": not quiet}
        agent.wait_idle()
        final = out / "final" / f"{name}.tar.gz"
        final.parent.mkdir(exist_ok=True)
        P.sh(client, box.id, "tar --exclude=.git -czf /work/final.tar.gz -C /app .")
        client.download_file(box.id, "/work/final.tar.gz", str(final))
    except Exception as e:  # noqa: BLE001 - recorded, never faked
        result["error"] = f"{type(e).__name__}: {e}"[:1500]
    finally:
        result["wall_seconds"] = round(time.time() - t0)
        if box is not None:
            try:
                P.save_checkpoints(client, box.id, out, name)
            except Exception as e:  # noqa: BLE001
                result["error"] += f" | checkpoints not saved: {type(e).__name__}: {e}"[:300]
            if session and password:
                try:
                    save_session(client, box.id, session, password, raw_dir)
                except Exception as e:  # noqa: BLE001
                    result["error"] += f" | session not saved: {e}"[:300]
            if hindsight:
                try:
                    worker_boxes = collect_coordinator(client, box.id, out / "hs" / name)
                except Exception as e:  # noqa: BLE001
                    result["error"] += f" | coordinator not collected: {e}"[:300]
            try:
                client.terminate(box.id)
            except Exception as e:  # noqa: BLE001
                result["error"] += f" | terminate failed for {box.id}: {e}"
        # The coordinator went with the box; its workers (and the winner kept asleep
        # for questions) end with it.
        for box_id in worker_boxes:
            try:
                client.terminate(box_id)
            except Exception:  # noqa: BLE001 - already gone
                pass
    P.write_result(out, result, numbers)
    return result
