from pathlib import Path

from fugue.core.agents.codex import CodexAdapter
from fugue.core.agents.job import Access, Job
from fugue.core.agents.prompts import Role


def config(role: Role) -> dict[str, object] | None:
    job = Job(role=role, name="n", instructions="", input="", cwd=Path(), access=Access.WORKTREE)
    return CodexAdapter._config(job)


def test_implementation_gets_no_github_token() -> None:
    assert config(Role.IMPLEMENTATION) == {
        "shell_environment_policy": {"set": {"GITHUB_TOKEN": "", "GH_TOKEN": ""}}
    }
