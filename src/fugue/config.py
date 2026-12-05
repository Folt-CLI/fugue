"""Configuration, one class per concern. Each is read from the environment and, for a setting
that can be kept in a file, from the settings files (see `Scope`)."""

from pathlib import Path
from typing import Any, ClassVar, Literal, Self

from pydantic import Field, PositiveInt, SecretStr, ValidationError
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from fugue.configfiles import ConfigFiles, Scope
from fugue.errors import ConfigError


class FileSource(PydanticBaseSettingsSource):
    """Reads one section from the settings files, the strongest scope winning.

    A secret is never read from a file, whatever it holds, and a setting that is local to a
    repository (`local_only`) is not read from the global file.
    """

    def __init__(
        self,
        settings_cls: type[BaseSettings],
        section: str,
        local_only: frozenset[str],
    ) -> None:
        super().__init__(settings_cls)
        files = ConfigFiles()
        merged: dict[str, Any] = {}
        for scope in Scope.order():
            for name, value in files.read(scope, section).items():
                if scope is Scope.GLOBAL and name in local_only:
                    continue
                merged[name] = value
        fields = settings_cls.model_fields
        self._data = {
            name: value
            for name, value in merged.items()
            if name in fields and fields[name].annotation is not SecretStr
        }

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return self._data.get(field_name), field_name, False

    def __call__(self) -> dict[str, Any]:
        return dict(self._data)


class Config(BaseSettings):
    """Base of every configuration class: read-only, and ignores unrelated variables.

    A class that sets `section` also reads that table of the settings files, below the
    environment: an argument or an environment variable wins over the files, and the files over
    the default. `local_only` names the settings that belong to one repository and are never
    taken from the global file.
    """

    model_config = SettingsConfigDict(frozen=True, extra="ignore", env_ignore_empty=True)

    section: ClassVar[str | None] = None
    local_only: ClassVar[frozenset[str]] = frozenset()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources = (init_settings, env_settings)
        if cls.section is None:
            return sources
        return (*sources, FileSource(settings_cls, cls.section, cls.local_only))

    @classmethod
    def load(cls) -> Self:
        """Read the configuration, turning a validation failure into a ConfigError."""
        try:
            return cls()
        except ValidationError as error:
            names = ", ".join(
                f"{cls.model_config.get('env_prefix', '')}{'.'.join(map(str, e['loc']))}".upper()
                for e in error.errors()
            )
            raise ConfigError(f"missing or invalid setting: {names}") from error


class GithubConfig(Config):
    """GITHUB_TOKEN: the token Fugue uses for GitHub. GITHUB_API_URL: another API address.
    GITHUB_PROJECT: the number of the project Fugue uses by default.
    GITHUB_REVIEWER_APP: the record of the reviewer app (`fugue-reviewer`), a JSON file with its
    app id, installation id and the path of its private key. Reviews and their comments are
    posted as the app when the file exists, and as the token's own account when it does not.

    The project can also be set once for a repository, with `fugue config set github.project 2`
    (it lives in `.fugue/config.toml`). It is never taken from the global file.
    """

    model_config = SettingsConfigDict(env_prefix="GITHUB_")

    section = "github"
    local_only = frozenset({"project"})

    token: SecretStr
    api_url: str = "https://api.github.com"
    project: int | None = None
    reviewer_app: Path = Path("~/.config/fugue/reviewer-app.json")


AgentKit = Literal["claude", "codex"]
"""The agent SDKs a role can be run on."""


class AgentsConfig(Config):
    """Extra guidance for each kind of agent: the path of a Markdown file, added after Fugue's own
    prompt for that agent and never replacing it. A relative path is from the repository root.

    FUGUE_AGENTS_INTERVIEW, _LOGIC, _DELEGATOR, _PLAN, _IMPLEMENTATION, _REVIEWER and
    _CONVERSATION, or
    `fugue config set agents.logic /some/path/guidance.md`.

    The `_provider` settings choose the agent SDK that takes a work role, for example
    `fugue config set agents.implementation_provider claude`. Unset keeps Fugue's choice.
    The analysis agent has none: only one SDK can give it its question tools.
    """

    model_config = SettingsConfigDict(env_prefix="FUGUE_AGENTS_")

    section = "agents"

    interview: Path | None = None
    logic: Path | None = None
    delegator: Path | None = None
    plan: Path | None = None
    implementation: Path | None = None
    reviewer: Path | None = None
    conversation: Path | None = None
    delegator_provider: AgentKit | None = None
    plan_provider: AgentKit | None = None
    implementation_provider: AgentKit | None = None
    reviewer_provider: AgentKit | None = None


class ExperimentConfig(Config):
    """The model and limits for one Question experiment."""

    model_config = SettingsConfigDict(env_prefix="FUGUE_EXPERIMENT_")

    section = "experiment"

    max_turns: PositiveInt = 30
    max_budget_usd: float = Field(default=2.0, gt=0, allow_inf_nan=False)
    model: str = Field(default="haiku", pattern=r"^[^-\s]\S*$")
