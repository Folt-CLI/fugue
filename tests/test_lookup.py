import asyncio
from pathlib import Path

import pytest

from fugue.core.agents import Access, AgentRunner, FakeAdapter, Prompts, Role
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.flow import ParentTickets
from fugue.core.reporting import SilentReporter
from fugue.core.work.delivery.lookup import Find, SdkLookup
from fugue.core.work.unit.decision import Decision

QUOTE = "Keep the branch version.\nRun the checks."
DECISION = Decision.make(
    "Which version?", ("Keep base", "Keep branch"), "Keep base", "", None, "The decision"
)
PARENTS = ParentTickets({7: QUOTE, 3: "Keep the base version."}, (5,))


def found(ticket: int = 7, answer: str = "2", quote: str = QUOTE) -> str:
    return (
        f"## Found in a parent\n\n**Ticket:** #{ticket}\n**Answer:** {answer}\n**Quote:** {quote}"
    )


def test_find_with_quote_in_named_parent_is_accepted() -> None:
    assert Find.parse(found(), DECISION, PARENTS) == Find(
        ticket=7, answer="2", choice="Keep branch", quote=QUOTE
    )


@pytest.mark.parametrize("matches", [True, False])
def test_quote_preserves_bold_labels(matches: bool) -> None:
    quote = "Keep the branch version.\n\n**Compatibility:** Run the checks."
    parents = ParentTickets({7: quote}, ())
    supplied = quote if matches else quote.replace("Run", "Skip")

    result = Find.parse(found(quote=supplied), DECISION, parents)

    if matches:
        assert result is not None
        assert result.quote == quote
    else:
        assert result is None


def test_written_answer_has_no_choice() -> None:
    assert Find.parse(found(answer="Keep both"), DECISION, PARENTS) == Find(
        ticket=7, answer="Keep both", choice=None, quote=QUOTE
    )


@pytest.mark.parametrize(
    "message",
    [
        found(3),
        found(5),
        "There is an answer somewhere.",
        "## Not found\n\n#7 and #3 disagree.",
        found(quote="keep the branch version."),
        found(quote="Keep the branch version. Run the checks."),
        found(answer="3"),
        found(answer="0"),
        found(answer="-1"),
        found() + "\n\n## Not found",
        found() + "\n\n" + found(),
        found(quote=""),
        found(answer=""),
    ],
)
def test_unverified_result_is_not_found(message: str) -> None:
    assert Find.parse(message, DECISION, PARENTS) is None


def test_job_is_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = FakeAdapter([found()])
    runner = AgentRunner({"claude": adapter})
    lookup = SdkLookup(runner, Prompts())

    assert asyncio.run(lookup.run(DECISION, PARENTS, 2, SilentReporter())) is not None
    job = adapter.sessions[0].job
    assert runner.adapter_for(Role.LOOKUP) is adapter
    assert "## Found in a parent" in job.instructions
    assert "## Not found" in job.instructions
    assert job.role is Role.LOOKUP
    assert job.name == "lookup 2"
    assert job.access is Access.READ_TOOLS
    assert not job.tools and not job.servers and not job.writable
    assert job.cwd != tmp_path
    assert not job.cwd.exists()
    assert job.input == (
        f"{DECISION.body}\n\n# Ticket #7\n\n{QUOTE}\n\n# Ticket #3\n\n{PARENTS.texts[3]}"
    )
    options = ClaudeAdapter()._options(job)
    assert options.tools == options.allowed_tools == []
