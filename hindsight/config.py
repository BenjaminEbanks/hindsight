"""Project configuration: .hindsight.toml loading and derived paths."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlparse

import tomllib
from pydantic import BaseModel, Field

DEFAULT_APP_NAME = "hindsight"

# Defaults for the snapshotter's private exclude list.
DEFAULT_SNAPSHOT_EXCLUDES = [
    ".env*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "*.p12",
    "*.pfx",
    "credentials*",
    ".aws/",
    ".ssh/",
    ".gnupg/",
]


class ProjectConfig(BaseModel):
    test_command: str = "python -m pytest -q"
    install_command: Optional[str] = None
    # Build worker boxes from this Dockerfile instead of the default image, for
    # projects whose toolchain it installs. The tools workers need are added.
    dockerfile: Optional[str] = None
    # Where the project expects to live, if not /repo. Linked to /repo in boxes.
    repo_alias: Optional[str] = None
    exclude: list[str] = Field(default_factory=list)
    max_file_mb: float = 5.0
    # The secret scan that blocks uploads, and the default excludes (.env*, keys, ...).
    # Off for benchmark tasks, whose code has strings that look like keys and .env
    # files that are part of the task.
    protect_secrets: bool = True


class BudgetConfig(BaseModel):
    per_session_usd: float = 15.0
    per_day_usd: float = 40.0


class InterruptConfig(BaseModel):
    """Limits on run starts, so toasts and deliveries have a limit too.

    max_per_session: runs a session may start. min_turns_between: user turns between
    one run's start and the next. Five would allow one run in most benchmark tasks and
    block the catch-up check, so it is 1: never two runs from the same turn.
    min_minutes_between is not read by anything."""

    min_minutes_between: float = 30.0
    min_turns_between: int = 1
    max_per_session: int = 3


class AdoptConfig(BaseModel):
    mode: str = "working-tree"  # working-tree | commit | branch
    post_adopt_test: bool = True


class ModelsConfig(BaseModel):
    """Which models fill each role, and the provider that serves them.

    Any provider with an OpenAI-compatible chat-completions endpoint and bearer-token
    auth works. The defaults use Sail inference. The judge deliberately differs from
    the worker's model family, to reduce self-preference."""

    worker: str = "zai-org/GLM-5.3"  # workers and the final worker
    # Kimi-K3 was the default until Sail stopped serving it (found 2026-11-28).
    judge: str = "zai-org/GLM-5.3-Flash"  # critics and chairman
    reviewer: str = "zai-org/GLM-5.3-Flash"  # detector and auditor
    # Added to every judge request. GLM-5.3-Flash on Sail honors this switch: a critique
    # took about 5 s and 100 tokens with it, against 26 s and 1,700 tokens without, and
    # 19-25 minutes on full-size prompts. Output caps don't help, since a capped reasoning
    # model returns no answer. Set to {} for a provider that rejects unknown fields.
    judge_params: dict = Field(
        default_factory=lambda: {"chat_template_kwargs": {"enable_thinking": False}})
    # OpenCode model options for workers. GLM-5.3-Flash with default reasoning spent most
    # steps reasoning to its token cap with no output: in the first eval runs 4 of 5
    # workers per run ran out of 15 minutes with no code. OpenCode sends reasoningEffort
    # as reasoning_effort, which Sail honors (a test prompt went from 197 s of reasoning
    # and no answer to 5 s with one). Set to {} to use the model's default.
    worker_options: dict = Field(default_factory=lambda: {"reasoningEffort": "low"})
    nudge: str = "zai-org/GLM-5.3-Flash"  # the sentence summarising a delivery
    # The OpenCode provider name for workers, which address models as <provider>/<model>.
    provider: str = "sail-research"
    base_url: str = "https://api.sailresearch.com/v1"
    # The environment variable holding the model key on this machine.
    api_key_env: str = "SAIL_API_KEY"
    # Some providers' newer models want max_completion_tokens instead.
    max_tokens_param: str = "max_tokens"
    # Model-name substring -> [input, output] USD per million tokens, for the budget.
    # A model matching nothing here or in budget.MODEL_PRICES is priced at the default.
    prices: dict[str, tuple[float, float]] = Field(default_factory=dict)
    # Boxes never hold the real key. This saved egress policy adds it to model calls and
    # nothing else, and a box that can't get the policy is closed. `hindsight box-key`
    # creates both the policy and the secret it reads.
    box_policy: str = "hindsight-inference-only"
    box_secret: str = "HINDSIGHT_MODEL_KEY"
    box_key_placeholder: str = "not-a-real-key"

    @property
    def uses_sail_inference(self) -> bool:
        return urlparse(self.base_url).hostname == "api.sailresearch.com"



class ExploreConfig(BaseModel):
    samples_per_strategy: int = 2
    # Governs every worker, including the final one. A run should take about as long as
    # one round of the session.
    worker_wall_clock_minutes: float = 5.0
    # How long past the limit the coordinator waits for a box to finish its summary,
    # tests and patch before giving up on it. Also added to the box's lifetime.
    box_slack_seconds: float = 300.0
    # The worker's last test run, after the agent stops. Bounded so it fits the slack.
    final_test_timeout_seconds: float = 120.0
    worker_max_tokens: int = 2_000_000
    worker_max_agent_turns: int = 200
    max_concurrent_boxes: int = 8
    poll_interval_seconds: float = 5.0


class ExperimentsConfig(BaseModel):
    """Settings treated as experiments: each is a guess,
    built as a setting so the evaluation can compare values.

    A turn the design review says yes to starts a run as soon as the turn has
    settled, and a finished design goes to the agent at the next gap between
    turns.

    winner_box_ttl_hours: how long the winning worker's box stays asleep after
    delivery, waiting for questions from the main agent.

    ask_wait_seconds: how long hindsight_ask waits for the answer before saying it
    will arrive later as a message.
    """

    # Workers per run, including the open worker, which starts from the code as it was
    # at the review. The auditor is asked for the rest as directions. Three (two
    # directions and the open worker) keeps a run near the length of a session round.
    workers_max: int = 3
    review_max_code_chars: int = 400_000
    settle_seconds: float = 3.0
    report_bugs: bool = False
    winner_box_ttl_hours: float = 24.0
    # How long hindsight_ask waits so the answer is the tool's result. Waking the box
    # and one agent turn usually fit; a slower answer arrives later as a message.
    ask_wait_seconds: float = 240.0
    # Evaluation only: user messages with exactly this text are dropped on arrival, so
    # the simulated user's reply to a design never reaches the detector.
    ignored_user_messages: list[str] = Field(default_factory=list)
    # Evaluation only: the first review on or after this turn says yes without asking
    # the model, so a run starts at a chosen point (0: never).
    force_review_at_turn: int = 0
    # A finished design waiting to be sent when the user says something new.
    # list_missed: send it at the next gap and list what it has not seen.
    # retry_final: send it back to the final worker to build those in first.
    late_messages: Literal["list_missed", "retry_final"] = "list_missed"
    # Reject a design that removed or weakened existing tests. Off: a rebuild from the
    # session's starting code has none of the old tests, so it would always fail.
    reject_weakened_tests: bool = False
    # Run the project's tests on the final design before sending it, with one retry.
    # Off: the design is sent as soon as the final worker finishes, so the evaluation
    # sees failures instead of having them filtered out.
    final_test_check: bool = False
    # When the detector runs. arrival: as soon as a message arrives, against the code as it
    # was then (the turn's pre-turn snapshot). turn_end: after the turn, once files settle.
    detect_on: Literal["arrival", "turn_end"] = "arrival"
    # When a run ends, ask the detector once about what it didn't see: the messages the
    # delivered design missed, or every message since the run started if it sent nothing.
    catch_up_check: bool = True


class CouncilConfig(BaseModel):
    """How a run's designs become one result. Workers propose; if more than one
    qualifies, critics review them anonymously and the chairman combines them
    into a plan; one final worker builds it on the latest code.

    - reviewers            critique calls, one per review lens; 0 skips critics
    - one_run_at_a_time    per session: no detection or launch while a run for
                           that session is ongoing, until its result is sent
                           or dropped. Other sessions are unaffected.
    - stream_worker_updates
                           send USER messages that arrive during a run into
                           each running worker's session, through a plugin in
                           its box (hindsight/box/updates_plugin)
    """

    reviewers: int = 3
    one_run_at_a_time: bool = True
    stream_worker_updates: bool = True


class HindsightConfig(BaseModel):
    project: ProjectConfig = Field(default_factory=ProjectConfig)
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    interrupts: InterruptConfig = Field(default_factory=InterruptConfig)
    adopt: AdoptConfig = Field(default_factory=AdoptConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    explore: ExploreConfig = Field(default_factory=ExploreConfig)
    experiments: ExperimentsConfig = Field(default_factory=ExperimentsConfig)
    council: CouncilConfig = Field(default_factory=CouncilConfig)
    app_name: str = DEFAULT_APP_NAME

    # Derived at load time.
    project_dir: Path = Field(default_factory=Path.cwd, exclude=True)
    config_path: Optional[Path] = Field(default=None, exclude=True)
    # Override for where hindsight keeps its data (tests, eval episodes).
    hindsight_home: Optional[Path] = None

    @property
    def project_id(self) -> str:
        """Stable id for this project directory (used under ~/.hindsight/projects/)."""
        digest = hashlib.sha256(str(self.project_dir.resolve()).encode()).hexdigest()[:12]
        slug = re.sub(r"[^a-z0-9]+", "-", self.project_dir.resolve().name.lower()).strip("-")
        return f"{slug}-{digest}"

    @property
    def hindsight_dir(self) -> Path:
        if self.hindsight_home is not None:
            return self.hindsight_home
        return Path.home() / ".hindsight" / "projects" / self.project_id

    @property
    def snapshot_repo(self) -> Path:
        return self.hindsight_dir / "snap.git"

    @property
    def db_path(self) -> Path:
        return self.hindsight_dir / "events.sqlite3"

    @property
    def spool_path(self) -> Path:
        return Path.home() / ".hindsight" / "spool" / f"{self.project_id}.jsonl"

    def all_snapshot_excludes(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        defaults = DEFAULT_SNAPSHOT_EXCLUDES if self.project.protect_secrets else []
        for pattern in defaults + list(self.project.exclude):
            if pattern not in seen:
                seen.add(pattern)
                out.append(pattern)
        return out


def load_config(project_dir: Path | str = ".", config_path: Path | None = None) -> HindsightConfig:
    """Load .hindsight.toml from project_dir (or an explicit path), with defaults."""
    project_dir = Path(project_dir).resolve()
    if config_path is None:
        config_path = project_dir / ".hindsight.toml"
    data: dict = {}
    if config_path.exists():
        with open(config_path, "rb") as f:
            data = tomllib.load(f)
    cfg = HindsightConfig(**data)
    cfg.project_dir = project_dir
    cfg.config_path = config_path if config_path.exists() else None
    return cfg
