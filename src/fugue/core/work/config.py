"""Settings of the work flow."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fugue.core.flow import FlowConfig


class WorkConfig(FlowConfig):
    """FUGUE_WORK_STARTED_STATUS: the project status a ticket moves to when work starts.
    FUGUE_WORK_STATUS_FIELD: the name of the project field that holds the status.
    FUGUE_WORK_WORKTREE_ROOT: the folder worktrees go in; default `.worktrees`, one folder per
    branch (`.worktrees/feature/1-title`). The default and a relative folder are relative to the
    main checkout.
    FUGUE_WORK_BASE_BRANCH: the branch work starts from; default the repository's default.
    FUGUE_WORK_SLUG_LENGTH: the longest slug in a branch or folder name.
    FUGUE_WORK_GATE: the gate: a name and a command for each check, run in the worktree in
    order, as a table (`[work.gate]` in a settings file, or JSON in the variable).
    FUGUE_WORK_GATE_TIMEOUT: the longest a single check may run, in seconds.
    FUGUE_WORK_CI_TIMEOUT: the longest to wait for the pull request's checks, in seconds.
    FUGUE_WORK_CI_INTERVAL: how often to look at them, in seconds.
    FUGUE_WORK_CI_GRACE: how long to wait for the first check to appear before taking the
    repository to have none, in seconds.
    FUGUE_WORK_AUTO, FUGUE_WORK_RECORD_RUNS and FUGUE_WORK_RUNS_DIR: see FlowConfig.
    FUGUE_WORK_HEADLESS: print progress as lines instead of using the screen.
    FUGUE_WORK_QUIET: show only the final line.

    Each can also be set with `fugue config set work.<name> <value>`; `base_branch` belongs to
    one repository and is never taken from the global file."""

    model_config = SettingsConfigDict(env_prefix="FUGUE_WORK_")

    section = "work"
    local_only = frozenset({"base_branch"})

    headless: bool = False
    quiet: bool = False
    todo_status: str = "S0: To Do"
    analysis_status: str = "S1: In Analysis"
    ready_status: str = "S2: Ready for Implementation"
    started_status: str = "S3: In Implementation"
    review_status: str = "S4: In Review"
    done_status: str = "S5: Done"
    disposition_field: str = "Disposition"
    unit_disposition: str = "Developed"
    parent_disposition: str = "Merged"
    status_field: str = "Status"
    worktree_root: Path | None = None
    base_branch: str | None = None
    slug_length: int = 40
    gate: dict[str, str] = Field(default_factory=dict)
    gate_timeout: float = 1800.0
    ci_timeout: float = 1800.0
    ci_interval: float = 15.0
    ci_grace: float = 60.0
