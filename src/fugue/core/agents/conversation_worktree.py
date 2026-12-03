"""Worktree changes made through the conversation agent."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from stat import S_IMODE
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any, Literal

import pygit2
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fugue.core.agents.tools import Tool
from fugue.core.gitops import CommitInfo, Commits
from fugue.core.reporting import ConversationWorktreeChanged, Message, Reporter
from fugue.errors import FlowError, FlowStopped, FugueError

if TYPE_CHECKING:
    from fugue.core.work.unit.commit import CommitMessage


class EditInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, description="File path relative to the run's worktree.")
    content: str | None = Field(description="New text, or null to delete the file.")
    old_text: str | None = Field(
        default=None, min_length=1, description="If supplied, replace this exact text once."
    )


class CommitInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, description="Include Summary and, for several files, Changes.")


class ConversationWorktree:
    """Reserve the next boundary for an edit and hold it until the worktree is clean."""

    def __init__(self, reporter: Reporter, thread: str) -> None:
        self._reporter = reporter
        self._thread = thread
        self._root: Path | None = None
        self._message: CommitMessage | None = None
        self._on_commit: Callable[[], Awaitable[None]] | None = None
        self._idle = asyncio.Event()
        self._idle.set()
        self._released = asyncio.Event()
        self._released.set()
        self._closed = False
        self._stopped_while_held = False
        self._requests = 0
        self._operation: asyncio.Task[str] | None = None
        self.files: tuple[str, ...] = ()

    def prepare(
        self, path: Path, message: "CommitMessage", on_commit: Callable[[], Awaitable[None]] | None
    ) -> None:
        self._root = path.resolve()
        self._message = message
        self._on_commit = on_commit

    @property
    def commit_prefix(self) -> str | None:
        return self._message.expected if self._message is not None and not self._closed else None

    def tools(self, in_flow_step: Callable[[], bool]) -> tuple[Tool, ...]:
        return (
            Tool(
                "edit_worktree_file",
                "Create, edit or delete a file in the unit's worktree. Waits for the current "
                "step to end. The run stays held until you commit the changes.",
                EditInput.model_json_schema(),
                lambda args: self._call(EditInput, args, self._edit, in_flow_step),
                available=lambda: self.commit_prefix is not None,
            ),
            Tool(
                "commit_worktree_changes",
                "Commit the conversation's changes using the prefix from read_run. "
                "A successful commit lets the run continue.",
                CommitInput.model_json_schema(),
                lambda args: self._call(CommitInput, args, self._commit, in_flow_step),
                available=lambda: self.commit_prefix is not None,
            ),
        )

    def step_started(self) -> None:
        self._idle.clear()

    def step_finished(self) -> None:
        self._idle.set()

    async def wait(self) -> None:
        """Wait before starting another step or finishing the run."""
        while not self._released.is_set():
            await self._released.wait()
        if self._stopped_while_held:
            raise FlowStopped("Stopped while the conversation held the worktree.")

    @property
    def held(self) -> bool:
        return bool(self._requests or self._operation is not None or self.files)

    def close(self) -> None:
        if not self._closed:
            self._stopped_while_held = self.held
        self._closed = True
        self._idle.set()
        self._released.set()

    async def stop(self) -> None:
        """Refuse new writes and wait for an admitted operation to finish."""
        self.close()
        if self._operation is not None:
            await asyncio.shield(self._operation)

    async def _call[T: BaseModel](
        self,
        model: type[T],
        args: dict[str, Any],
        action: Callable[[Path, T], Awaitable[str]],
        in_flow_step: Callable[[], bool],
    ) -> str:
        try:
            data = model.model_validate(args)
            if self._root is None:
                raise FlowError("The unit's worktree is not ready.")
            if in_flow_step():
                raise FlowError(
                    "This step is waiting for the conversation to end. Edit after it ends."
                )
        except ValidationError as error:
            return json.dumps({"error": error.errors()[0]["msg"]})
        except FlowError as error:
            return json.dumps({"error": str(error)})

        self._requests += 1
        self._released.clear()
        try:
            await self._idle.wait()
            while self._operation is not None and not self._closed:
                await asyncio.shield(self._operation)
            if self._closed:
                return json.dumps({"error": "The run no longer allows worktree changes."})
            self._operation = asyncio.create_task(self._perform(action, self._root, data))
            return await asyncio.shield(self._operation)
        finally:
            self._requests -= 1
            self._release_if_clean()

    async def _perform[T: BaseModel](
        self, action: Callable[[Path, T], Awaitable[str]], root: Path, data: T
    ) -> str:
        try:
            return await action(root, data)
        except (FugueError, OSError, ValueError, pygit2.GitError) as error:
            return json.dumps({"error": str(error), "uncommitted": self.files})
        finally:
            self._operation = None
            self._release_if_clean()

    def _release_if_clean(self) -> None:
        if self._closed or not self.held:
            self._released.set()

    async def _edit(self, root: Path, data: EditInput) -> str:
        path = self._file(root, data.path)
        relative = path.relative_to(root).as_posix()
        repo = pygit2.Repository(str(root))
        self._check_changes(set(repo.status()))
        if (
            relative not in self.files
            and relative not in repo.index
            and repo.path_is_ignored(relative)
        ):
            raise FlowError(f"{relative} is ignored by Git and cannot be committed.")
        content = data.content
        if content is None:
            if data.old_text is not None:
                raise FlowError("Supply new text when replacing existing text.")
            path.unlink()
            action: Literal["written", "deleted"] = "deleted"
        else:
            if data.old_text is not None:
                original = path.read_bytes().decode()
                if original.count(data.old_text) != 1:
                    raise FlowError("The text to replace must occur exactly once.")
                content = original.replace(data.old_text, content, 1)
            self._write(path, content)
            action = "written"

        # Keep the hold even if checking Git status fails after the file was written.
        self.files = tuple(sorted({*self.files, relative}))
        await self._record(root, action, (relative,))
        return json.dumps({"file": relative, "uncommitted": self.files})

    async def _commit(self, root: Path, data: CommitInput) -> str:
        assert self._message is not None
        repo = pygit2.Repository(str(root))
        changed = self._refresh_files(root, repo)
        if not self.files:
            raise FlowError("There are no uncommitted conversation changes.")
        self._check_changes(changed)
        ignored = set(self.files) - changed
        if ignored:
            raise FlowError("Git ignores these uncommitted files: " + ", ".join(sorted(ignored)))
        info = CommitInfo(sha="pending", subject=data.subject, body=data.body)
        problems = self._message.problems(info)
        headings = {line.strip().rstrip(":").strip("*") for line in data.body.splitlines()}
        if len(changed) > 1 and "Changes" not in headings:
            problems.append("Include a Changes section when the commit touches several files.")
        if problems:
            raise FlowError("\n".join(problems))

        committed = self.files
        sha = await Commits(root).commit(f"{data.subject}\n\n{data.body}")
        try:
            await self._record(root, "committed", committed, commit=sha)
        finally:
            if self._on_commit is not None:
                await self._on_commit()
        return json.dumps({"commit": sha, "uncommitted": self.files})

    async def _record(
        self,
        root: Path,
        action: Literal["written", "deleted", "committed"],
        files: tuple[str, ...],
        *,
        commit: str | None = None,
    ) -> None:
        """Check what remains and record the mutation even if that check fails."""
        try:
            self._refresh_files(root, pygit2.Repository(str(root)))
        finally:
            await self._reporter.report(
                ConversationWorktreeChanged(
                    thread=self._thread,
                    action=action,
                    files=files,
                    uncommitted=self.files,
                    commit=commit,
                )
            )
            if self.files:
                await self._reporter.report(
                    Message(
                        text="The run is held. Uncommitted conversation files: "
                        + ", ".join(self.files),
                        level="warning",
                    )
                )

    def _check_changes(self, changed: set[str]) -> None:
        unrelated = changed.difference(self.files)
        if unrelated:
            raise FlowError(
                "The worktree has changes outside the conversation: " + ", ".join(sorted(unrelated))
            )

    def _refresh_files(self, root: Path, repo: pygit2.Repository) -> set[str]:
        changed = set(repo.status())
        self.files = tuple(
            path
            for path in self.files
            if path in changed
            or (path not in repo.index and (root / path).exists() and repo.path_is_ignored(path))
        )
        return changed

    @staticmethod
    def _file(root: Path, name: str) -> Path:
        relative = Path(name)
        if (
            relative.anchor
            or not relative.parts
            or any(
                part == ".." or part.rstrip(" .").casefold() == ".git" for part in relative.parts
            )
        ):
            raise FlowError("Use a file path inside the unit's worktree.")
        path = root
        for part in relative.parts:
            path /= part
            if path.is_symlink() or (path / ".git").exists():
                raise FlowError("Use a regular file in the worktree, outside nested repositories.")
        if path.exists() and not path.is_file():
            raise FlowError("Use a regular file in the unit's worktree.")
        return path

    @staticmethod
    def _write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            try:
                file.write(content.encode())
                file.close()
                if path.exists():
                    temporary.chmod(S_IMODE(path.stat().st_mode))
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
