"""The ticket lock for a Question run."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from fugue.core.gitops import LockHolder
from fugue.errors import RepositoryError


class TicketLock:
    """Keep one Question run per repository and ticket across local checkouts.

    The lock on the directory is released by the operating system if the run is killed.
    The holder record survives so the next run can ask before taking over.
    """

    def __init__(self, repository: str, number: int) -> None:
        self._subject = f"Question #{number}"
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
        key = sha256(repository.casefold().encode()).hexdigest()
        self._directory = state / "fugue" / "ticket-locks" / key / str(number)
        self._holder = self._directory / "holder.json"

    @property
    def directory(self) -> Path:
        return self._directory

    @contextmanager
    def reserve(self) -> Iterator[LockHolder | None]:
        """Exclude other runs while checking the holder, admitting the run and doing its work."""
        try:
            import fcntl
        except ImportError as error:
            raise RepositoryError(
                f"{self._subject} needs ticket locking on this platform"
            ) from error
        try:
            self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self._directory, os.O_RDONLY)
        except OSError as error:
            raise RepositoryError(
                f"Cannot open the ticket lock for {self._subject}: {error}"
            ) from error
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RepositoryError(f"{self._subject} is held by another live run") from None
            except OSError as error:
                raise RepositoryError(f"Cannot lock {self._subject}: {error}") from error
            yield self._previous_holder()
        finally:
            os.close(fd)

    def _previous_holder(self) -> LockHolder | None:
        try:
            return LockHolder.model_validate_json(self._holder.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise RepositoryError(
                f"Cannot read the ticket lock for {self._subject}: {error}"
            ) from error

    @contextmanager
    def hold(self, run_id: str) -> Iterator[None]:
        """Record an admitted run while the reservation is held."""
        mine = LockHolder(pid=os.getpid(), run_id=run_id, since=datetime.now(UTC))
        pending = self._holder.with_suffix(".tmp")
        try:
            pending.write_text(mine.model_dump_json(), encoding="utf-8")
            pending.replace(self._holder)
        except OSError as error:
            raise RepositoryError(
                f"Cannot record the ticket lock for {self._subject}: {error}"
            ) from error
        try:
            yield
        finally:
            self._holder.unlink()
