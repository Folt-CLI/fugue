"""Run experiment commands with an isolated filesystem and package-only network."""

import asyncio
import errno
import os
import platform
import socket
import struct
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Thread
from typing import ClassVar

import pygit2

from fugue.core.agents.experiment_packages import PACKAGE_RELAY, ExperimentPackages
from fugue.core.agents.experiment_secrets import holds_secrets
from fugue.core.process import CommandResult, run_command
from fugue.errors import AgentError


class ExperimentSandbox:
    """A disposable snapshot of HEAD, with one entry point for running commands."""

    _BWRAP = Path("/usr/bin/bwrap")
    _PYTHON = "/usr/bin/python3"
    _ROOT = "/experiment"
    _SYSTEM_COMMANDS: ClassVar[tuple[str, ...]] = (
        "bash",
        "cat",
        "chmod",
        "cp",
        "env",
        "find",
        "grep",
        "head",
        "ls",
        "mkdir",
        "mv",
        "readlink",
        "rm",
        "sed",
        "sh",
        "sort",
        "tail",
        "touch",
        "tr",
        "uname",
        "wc",
    )
    _PROBE = """
import errno
import os
import socket
from pathlib import Path

assert Path.cwd() == Path("/experiment/repo")
assert not any(Path(p).exists() for p in ("/proc", "/sys", "/run", "/home", "/root"))
assert not any(k in os.environ for k in ("SSH_AUTH_SOCK", "GH_TOKEN", "GITHUB_TOKEN"))
Path("../tmp/probe").touch()
Path("../tmp/probe").unlink()
try:
    Path("/outside").touch()
except OSError as error:
    assert error.errno in (errno.EROFS, errno.EACCES)
else:
    raise RuntimeError("the sandbox root is writable")
for family, address in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
    try:
        # Connecting a datagram socket checks the route without sending a packet.
        with socket.socket(family, socket.SOCK_DGRAM) as route:
            route.connect((address, 9))
    except OSError as error:
        assert error.errno in (errno.ENETUNREACH, errno.EAFNOSUPPORT)
    else:
        raise RuntimeError("the sandbox has an external network route")
"""

    def __init__(self, directory: Path, policy: bytes) -> None:
        self._directory = directory
        self._policy = policy
        self._lock = asyncio.Lock()
        self._ready = False

    @classmethod
    @asynccontextmanager
    async def open(
        cls, repository: Path, *, directory: Path | None = None
    ) -> AsyncIterator["ExperimentSandbox"]:
        """Check isolation before yielding a sandbox. Remove it on exit."""
        if platform.system() != "Linux" or not os.access(cls._BWRAP, os.X_OK):
            raise AgentError("Experiment sandbox requires Linux with Bubblewrap at /usr/bin/bwrap.")
        policy = cls._socket_policy()
        async with AsyncExitStack() as cleanup:
            try:
                temporary = cleanup.enter_context(
                    TemporaryDirectory(prefix="sandbox-", dir=directory)
                )
                root = Path(temporary).resolve()
                sandbox = cls(root, policy)
                sandbox._prepare(repository)
                packages = cleanup.enter_context(ExperimentPackages(root / "packages.sock"))
                server = Thread(target=packages.serve_forever, daemon=True)
                server.start()
                cleanup.push_async_callback(sandbox._close, packages)
                await sandbox._preflight()
            except (OSError, pygit2.GitError) as error:
                raise AgentError(f"Experiment sandbox failed: {error}") from error
            sandbox._ready = True
            yield sandbox

    async def _close(self, packages: ExperimentPackages) -> None:
        self._ready = False
        async with self._lock:
            await asyncio.to_thread(packages.shutdown)

    def _prepare(self, repository: Path) -> None:
        workspace = self._directory / "workspace"
        workspace.mkdir()
        for name in ("home", "tmp", "repo"):
            (workspace / name).mkdir()
        self._copy_tree(self._head_tree(repository), workspace / "repo", PurePosixPath())

    @classmethod
    def _head_tree(cls, repository: Path) -> pygit2.Tree:
        git_directory = pygit2.discover_repository(str(repository.resolve()))
        if git_directory is None:
            raise AgentError("Cannot copy the experiment files because there is no Git repository.")
        repo = pygit2.Repository(git_directory)
        if repo.head_is_unborn:
            raise AgentError(
                "Cannot copy the experiment files because the repository has no commit."
            )
        return repo.head.peel(pygit2.Commit).tree

    @classmethod
    def left_out(cls, repository: Path) -> tuple[str, ...]:
        """List the paths excluded by the secret file rule in the current HEAD."""
        return tuple(sorted(cls._left_out_paths(cls._head_tree(repository), PurePosixPath())))

    @classmethod
    def _left_out_paths(cls, tree: pygit2.Tree, prefix: PurePosixPath) -> Iterator[str]:
        for entry in tree:
            path = prefix / os.fsdecode(entry.raw_name or b"")
            if isinstance(entry, pygit2.Tree):
                yield from cls._left_out_paths(entry, path)
            elif isinstance(entry, pygit2.Blob) and cls._blob_holds_secrets(path, entry):
                yield path.as_posix()

    @staticmethod
    def _blob_holds_secrets(path: PurePosixPath, entry: pygit2.Blob) -> bool:
        # A symlink target can look like an empty assignment, but it is not an example file.
        return holds_secrets(
            path, lambda: b"\0" if entry.filemode == pygit2.GIT_FILEMODE_LINK else entry.data
        )

    @classmethod
    def _copy_tree(cls, tree: pygit2.Tree, directory: Path, prefix: PurePosixPath) -> None:
        for entry in tree:
            name = os.fsdecode(entry.raw_name or b"")
            if name.casefold() in ("", ".", "..", ".git") or "/" in name:
                raise AgentError("Cannot copy an unsafe path from the commit into the experiment.")
            path = directory / name
            if entry.filemode == pygit2.GIT_FILEMODE_COMMIT:
                # Git tracks the submodule reference, not the files in its checkout.
                path.mkdir()
            elif isinstance(entry, pygit2.Tree):
                path.mkdir()
                cls._copy_tree(entry, path, prefix / name)
            elif isinstance(entry, pygit2.Blob):
                if cls._blob_holds_secrets(prefix / name, entry):
                    continue
                if entry.filemode == pygit2.GIT_FILEMODE_LINK:
                    path.symlink_to(os.fsdecode(entry.data))
                else:
                    path.write_bytes(entry.data)
                    if entry.filemode == pygit2.GIT_FILEMODE_BLOB_EXECUTABLE:
                        path.chmod(0o755)

    async def _preflight(self) -> None:
        result = await self._run([self._PYTHON, "-I", "-S", "-c", self._PROBE], timeout=10)
        if result.returncode != 0 or result.timed_out:
            reason = result.stderr.strip() or (
                "the isolation check timed out"
                if result.timed_out
                else f"the isolation check exited with status {result.returncode}"
            )
            raise AgentError(f"Cannot enforce experiment sandbox boundaries: {reason}")
        result = await self._run([self._PYTHON, "-I", "-m", "venv", "../venv"], timeout=30)
        if result.returncode != 0 or result.timed_out:
            reason = result.stderr.strip() or "the Python environment could not be prepared"
            raise AgentError(f"Cannot prepare the experiment package installer: {reason}")

    async def run(self, argv: Sequence[str], *, timeout: float | None = None) -> CommandResult:
        """Run a command inside the snapshot, with bounded output and cancellation."""
        if not argv:
            raise ValueError("The experiment command cannot be empty.")
        async with self._lock:
            if not self._ready:
                raise AgentError("The experiment sandbox is not open.")
            return await self._run(argv, timeout=timeout)

    async def _run(self, argv: Sequence[str], *, timeout: float | None) -> CommandResult:
        with TemporaryFile(dir=self._directory) as rules:
            rules.write(self._policy)
            rules.seek(0)
            return await run_command(
                [
                    *self._launcher(),
                    "--seccomp",
                    str(rules.fileno()),
                    "--",
                    self._PYTHON,
                    "-I",
                    "-S",
                    "-c",
                    PACKAGE_RELAY,
                    *argv,
                ],
                pass_fds=(rules.fileno(),),
                timeout=timeout,
            )

    def _launcher(self) -> list[str]:
        args = [
            str(self._BWRAP),
            "--unshare-all",
            "--unshare-user",
            "--disable-userns",
            "--cap-drop",
            "ALL",
            "--die-with-parent",
            "--new-session",
            "--clearenv",
            "--hostname",
            "experiment",
            "--bind",
            str(self._directory / "workspace"),
            self._ROOT,
            "--ro-bind",
            str(self._directory / "packages.sock"),
            "/packages.sock",
            "--dev",
            "/dev",
            "--remount-ro",
            "/dev",
            "--ro-bind-try",
            "/usr/share/python-wheels",
            "/usr/share/python-wheels",
        ]
        for name in ("lib", "lib64"):
            for path in (Path("/usr") / name, Path("/") / name):
                if path.is_symlink():
                    args.extend(("--symlink", os.readlink(path), str(path)))
                elif path.is_dir():
                    args.extend(("--ro-bind", str(path), str(path)))
        for directory in sorted(Path("/usr/lib").glob("python3.*")):
            for name in ("site-packages", "dist-packages"):
                if (directory / name).is_dir():
                    package_path = str(directory / name)
                    args.extend(("--tmpfs", package_path, "--remount-ro", package_path))
        dist_packages = "/usr/lib/python3/dist-packages"
        if Path(dist_packages).is_dir():
            args.extend(("--tmpfs", dist_packages, "--remount-ro", dist_packages))
        for name in (*self._SYSTEM_COMMANDS, "python3"):
            executable = f"/usr/bin/{name}"
            args.extend(("--ro-bind-try", executable, executable))
        args.extend(
            (
                "--symlink",
                "usr/bin",
                "/bin",
                "--symlink",
                f"{self._ROOT}/tmp",
                "/tmp",
                "--setenv",
                "HOME",
                f"{self._ROOT}/home",
                "--setenv",
                "TMPDIR",
                f"{self._ROOT}/tmp",
                "--setenv",
                "PATH",
                f"{self._ROOT}/venv/bin:/usr/bin",
                "--setenv",
                "LC_ALL",
                "C.UTF-8",
                "--chdir",
                f"{self._ROOT}/repo",
                "--remount-ro",
                "/",
            )
        )
        return args

    @staticmethod
    def _socket_policy() -> bytes:
        # Linux seccomp's classic BPF layout from linux/filter.h and linux/seccomp.h.
        # Only native 64-bit ABIs are accepted. The x32 syscall bit is rejected too.
        match platform.machine():
            case "x86_64":
                arch, socket_call, socketpair = 0xC000003E, 41, 53
                blocked = (248, 249, 250, 298, 321, 425)
            case "aarch64":
                arch, socket_call, socketpair = 0xC00000B7, 198, 199
                blocked = (217, 218, 219, 241, 280, 425)
            case _:
                raise AgentError("Experiment sandbox has no seccomp policy for this architecture.")
        load, equal, greater_equal, ret = 0x20, 0x15, 0x35, 0x06
        kill, deny, allow = 0x80000000, 0x00050000 | errno.EPERM, 0x7FFF0000
        rules = [
            (load, 0, 0, 4),  # seccomp_data.arch
            (equal, 1, 0, arch),
            (ret, 0, 0, kill),
            (load, 0, 0, 0),  # seccomp_data.nr
            (greater_equal, 0, 1, 0x40000000),
            (ret, 0, 0, kill),
        ]
        # Keyrings, perf events, BPF and io_uring provide access outside the
        # experiment's namespaces or can bypass the socket filter.
        for syscall in blocked:
            rules.extend(((equal, 0, 1, syscall), (ret, 0, 0, deny)))
        rules.extend(
            (
                (equal, 2, 0, socket_call),
                (equal, 1, 0, socketpair),
                (ret, 0, 0, allow),
                (load, 0, 0, 16),  # seccomp_data.args[0], the socket family
                (equal, 2, 0, socket.AF_UNIX),
                (equal, 1, 0, socket.AF_INET),
                (equal, 0, 1, socket.AF_INET6),
                (ret, 0, 0, allow),
                (ret, 0, 0, deny),
            )
        )
        return b"".join(struct.pack("<HBBI", *rule) for rule in rules)
