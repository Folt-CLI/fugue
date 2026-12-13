import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from githubkit.exception import RequestError

from fugue.core.flow import ReadContext, TicketContext
from fugue.core.reporting import SilentReporter
from fugue.core.work.delivery.resolver_input import ResolverInput
from fugue.errors import GitHubError
from fugue.models import Ticket

SUMMARY = "Keep compatible behavior."

BODY = """## Summary

Keep compatible behavior.

## Scope

Unrelated scope.

## Solution

Omit this introduction.

### Flow

1. Leave out the flow.

### Constraints

1. Keep the old result.
   Keep this continuation.
2. Preserve the branch history.

Omit this prose.

### Rules

1. Leave out these rules.

## Details

Omit these details.
"""


def ticket(number: int, body: str) -> Ticket:
    return Ticket(
        number=number,
        title="Title",
        body=body,
        issue_type="Feature",
        state="open",
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url=f"https://github.com/o/r/issues/{number}",
    )


def read(get: AsyncMock, numbers: tuple[int, ...]) -> TicketContext:
    github = MagicMock()
    github.issue.get = get
    return asyncio.run(ReadContext(github, SilentReporter()).perform(numbers))


def test_extract_has_summary_and_constraints() -> None:
    result = read(AsyncMock(return_value=ticket(3, BODY)), (3,))

    assert result.extracts == {
        3: f"{SUMMARY}\n\n1. Keep the old result.\n   Keep this continuation.\n"
        "2. Preserve the branch history."
    }


def test_extract_keeps_constraint_paragraphs() -> None:
    body = BODY.replace(
        "   Keep this continuation.",
        "   Keep this continuation.\n\n   Reject unsigned releases.\n\n   Keep audit records.",
    )
    body = body.replace("Omit this prose.", "Omit this prose.\n\n   Omit this paragraph too.")

    result = read(AsyncMock(return_value=ticket(3, body)), (3,))

    assert result.extracts == {
        3: f"{SUMMARY}\n\n1. Keep the old result.\n   Keep this continuation.\n\n"
        "   Reject unsigned releases.\n\n   Keep audit records.\n"
        "2. Preserve the branch history."
    }


@pytest.mark.parametrize("fence", ["```", "~~~", "````"])
def test_fenced_examples_are_ignored(fence: str) -> None:
    example = f"{fence}markdown\n### Constraints\n\n1. Example only.\n{fence}"
    body = BODY.replace("Omit this introduction.", example)
    body = body.replace("Omit this prose.", example)

    result = read(AsyncMock(return_value=ticket(3, body)), (3,))

    assert result.extracts == {
        3: f"{SUMMARY}\n\n1. Keep the old result.\n   Keep this continuation.\n"
        "2. Preserve the branch history."
    }


def test_shorter_fence_does_not_end_example() -> None:
    body = BODY.replace(
        "Omit this introduction.",
        "````markdown\n```\n## Details\n### Constraints\n\n1. Example only.\n````",
    )

    result = read(AsyncMock(return_value=ticket(3, body)), (3,))

    assert result.extracts[3].endswith("2. Preserve the branch history.")
    assert "Example only" not in result.extracts[3]


def test_only_named_tickets_read() -> None:
    get = AsyncMock(
        side_effect=lambda n: ticket(
            n, "## Summary\n\nSummary only\n\n## Agreed in #3\n\n- C1: Omit"
        )
    )

    result = read(get, (7, 3, 7))

    assert get.await_args_list == [call(7), call(3)]
    assert result.extracts == {7: "Summary only", 3: "Summary only"}


@pytest.mark.parametrize(
    "error", [RequestError(RuntimeError("offline")), GitHubError("unreadable")]
)
def test_unreadable_ticket(error: Exception) -> None:
    get = AsyncMock(side_effect=[error, ticket(4, "## Summary\n\nA readable ticket")])

    result = read(get, (9, 4))

    assert result.unreadable == (9,)
    assert result.extracts == {4: "A readable ticket"}
    assert get.await_args_list == [call(9), call(4)]


@pytest.mark.parametrize(
    ("body", "extract"),
    [
        ("Plain body text", ""),
        ("## Summary\n\nSummary alone.", "Summary alone."),
        ("## Solution\n\n### Constraints\n\n1. Constraint alone.", "1. Constraint alone."),
    ],
)
def test_ticket_without_sections(body: str, extract: str) -> None:
    result = read(AsyncMock(return_value=ticket(3, body)), (3,))

    assert result.extracts == {3: extract}
    rendered = ResolverInput((), (), (), context=result).render()
    assert f"# Ticket #3\n\n{extract or 'no Summary or constraints'}" in rendered
