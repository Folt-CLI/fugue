"""Report the parts of a step: the real operations it is made of."""

from types import TracebackType

from fugue.core.reporting.events import PartFinished, PartStarted
from fugue.core.reporting.reporter import Reporter


class Part:
    """One operation inside a step, reported as it starts and as it ends.

        async with Part(reporter, "Read the project fields") as part:
            fields = await read()
            part.detail = f"{len(fields)} fields"

    The step it belongs to is the one that is running. An error ends the part as failed and goes
    on being raised. A step lists its parts before it runs (`Step.parts`), so an interface can
    show them ahead.
    """

    def __init__(self, reporter: Reporter, name: str) -> None:
        self._reporter = reporter
        self._name = name
        self.detail = ""

    async def __aenter__(self) -> "Part":
        await self._reporter.report(PartStarted(part=self._name))
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        await self._reporter.report(
            PartFinished(part=self._name, ok=error is None, detail=self.detail)
        )
