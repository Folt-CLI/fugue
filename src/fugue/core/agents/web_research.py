"""Check a public research query before the provider sends it to web search."""

import os
import re
import unicodedata
from pathlib import Path
from typing import ClassVar

import pygit2
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class WebSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2, max_length=150)
    allowed_domains: list[str] = Field(default_factory=list, max_length=0)
    blocked_domains: list[str] = Field(default_factory=list, max_length=0)


class WebResearch:
    """Keep known private values and identifying formats out of public searches."""

    _WORDS: ClassVar[re.Pattern[str]] = re.compile(r"[\w .+\-]+")
    _IDENTIFIERS: ClassVar[re.Pattern[str]] = re.compile(
        r"\b(?:github_pat_|gh[pousr]_|sk[-_]|xox[baprs]-|AKIA)\w+"
        r"|\b[\w-]{32,}\b"
        r"|\b(?:\d[ .-]*){7}"
        r"|\b\d{1,3}(?:\.\d{1,3}){3}\b",
        re.IGNORECASE,
    )
    _PRIVATE_ENV: ClassVar[re.Pattern[str]] = re.compile(
        r"TOKEN|SECRET|PASSWORD|API_?KEY|CREDENTIAL|EMAIL|USERNAME|^USER$|^LOGNAME$|^HOSTNAME$",
        re.IGNORECASE,
    )

    def __init__(self, cwd: Path) -> None:
        values = [value for key, value in os.environ.items() if self._PRIVATE_ENV.search(key)]
        if (git_dir := pygit2.discover_repository(str(cwd))) is not None:
            config = pygit2.Repository(git_dir).config
            for key in ("user.name", "user.email"):
                if key in config and (value := config[key]) is not None:
                    values.append(value)
        self._private = tuple(
            re.compile(rf"(?<!\w){re.escape(self._normalize(value))}(?!\w)")
            for value in values
            if value.strip()
        )

    def permits(self, arguments: object) -> bool:
        try:
            data = WebSearchInput.model_validate(arguments)
        except ValidationError:
            return False
        query = self._normalize(data.query)
        return bool(
            query and self._WORDS.fullmatch(query) and not self._IDENTIFIERS.search(query)
        ) and not any(private.search(query) for private in self._private)

    @staticmethod
    def _normalize(text: str) -> str:
        return " ".join(unicodedata.normalize("NFKC", text).casefold().split())
