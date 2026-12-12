import asyncio
from unittest.mock import MagicMock, call

import pytest
from test_read_parent import RecordingReporter, ticket
from test_read_parent import github as github
from test_read_parent import reporter as reporter

from fugue.core.flow import ReadParentTickets
from fugue.errors import GitHubError


@pytest.mark.parametrize(
    ("kind", "body", "parent_kind", "expected"),
    [
        ("Task", "", "Feature", [2, 3, 4]),
        ("Feature", "**Builds on**\n\n- #3\n- #4", "Epic", [3, 4, 2]),
        ("Task", "", None, []),
        ("Task", "", "Epic", [2]),
        ("Task", "", "Incident", [2]),
        ("Feature", "**Builds on**\n\n- #1, #3, #2 and #3", "Question", [3, 2]),
    ],
)
def test_parent_shapes(
    kind: str,
    body: str,
    parent_kind: str | None,
    expected: list[int],
    github: MagicMock,
    reporter: RecordingReporter,
) -> None:
    if parent_kind:
        github.issue.parent.return_value = ticket(2, parent_kind).model_copy(
            update={"body": "**Builds on**\n\n- #3\n- #4"}
        )

    result = asyncio.run(
        ReadParentTickets(github, reporter).perform(
            ticket(1, kind).model_copy(update={"body": body})
        )
    )

    assert result.texts == dict.fromkeys(expected, "")
    assert list(result.texts) == expected
    assert result.skipped == ()
    assert github.issue.get.await_args_list == [call(number) for number in expected]


@pytest.mark.parametrize("all_unreadable", [False, True])
def test_unreadable_parents(
    all_unreadable: bool, github: MagicMock, reporter: RecordingReporter
) -> None:
    body = (
        "## Summary\n\nSummary.\n\n## Scope\n\nScope.\n\n"
        "## Solution\n\n### Constraints\n\n1. Constraint.\n\n## Details\n\nDetails."
    )
    closed = ticket(3, "Feature").model_copy(update={"body": body, "state": "closed"})
    failure = GitHubError("unreadable")
    github.issue.get.side_effect = [failure if all_unreadable else closed, failure]
    delivery = ticket(1, "Feature").model_copy(update={"body": "**Builds on**\n\n- #3\n- #4"})

    result = asyncio.run(ReadParentTickets(github, reporter).perform(delivery))

    assert result.texts == (
        {} if all_unreadable else {3: "Summary.\n\n### Constraints\n\n1. Constraint."}
    )
    assert result.skipped == ((3, 4) if all_unreadable else (4,))
    assert github.issue.mock_calls == [call.parent(1), call.get(3), call.get(4)]


def test_parent_lookup_error_propagates(github: MagicMock, reporter: RecordingReporter) -> None:
    github.issue.parent.side_effect = GitHubError("unreadable")
    with pytest.raises(GitHubError, match="unreadable"):
        asyncio.run(ReadParentTickets(github, reporter).perform(ticket(1, "Task")))


def test_grouping_parent_in_another_repository_is_skipped(
    github: MagicMock, reporter: RecordingReporter
) -> None:
    github.issue.parent.return_value = ticket(2, "Epic").model_copy(
        update={"url": "https://github.com/Folt-CLI/other/issues/2"}
    )
    github.issue.get.return_value = ticket(2, "Feature").model_copy(
        update={"body": "## Summary\n\nAn unrelated local ticket."}
    )

    result = asyncio.run(ReadParentTickets(github, reporter).perform(ticket(1, "Task")))

    assert result.texts == {}
    assert result.skipped == (2,)
    github.issue.get.assert_not_awaited()


def test_builds_on_colon_declaration(github: MagicMock, reporter: RecordingReporter) -> None:
    delivery = ticket(1, "Feature").model_copy(update={"body": "## Scope\n\nBuilds on: #421"})
    github.issue.get.return_value = ticket(421, "Feature").model_copy(
        update={"state": "closed", "body": "## Summary\n\nA settled decision."}
    )

    result = asyncio.run(ReadParentTickets(github, reporter).perform(delivery))

    assert result.texts == {421: "A settled decision."}
    assert result.skipped == ()
    github.issue.get.assert_awaited_once_with(421)


@pytest.mark.parametrize("kind", ["Feature", "Task"])
@pytest.mark.parametrize("declaration", ["Builds on #3", "**Builds on**\n\n- #3"])
def test_only_declared_builds_on_are_read(
    kind: str, declaration: str, github: MagicMock, reporter: RecordingReporter
) -> None:
    body = f"""## Summary

This example builds on #16.

## Solution

```markdown
Builds on #19

**Builds on**

- #17
```

## Scope

{declaration}

```markdown
- #18
```
"""
    delivery = ticket(1, kind)
    if kind == "Feature":
        delivery = delivery.model_copy(update={"body": body})
        expected = [3]
    else:
        github.issue.parent.return_value = ticket(2, "Feature").model_copy(update={"body": body})
        expected = [2, 3]

    result = asyncio.run(ReadParentTickets(github, reporter).perform(delivery))

    assert list(result.texts) == expected
    assert github.issue.get.await_args_list == [call(number) for number in expected]


def test_builds_on_reason_does_not_add_parent_tickets(
    github: MagicMock, reporter: RecordingReporter
) -> None:
    body = "## Scope\n\n**Builds on**\n\n- #421 and #422: Reuse the behavior discussed in #17."
    delivery = ticket(1, "Feature").model_copy(update={"body": body})

    result = asyncio.run(ReadParentTickets(github, reporter).perform(delivery))

    assert list(result.texts) == [421, 422]
    assert github.issue.get.await_args_list == [call(421), call(422)]


def test_builds_on_declaration_in_analysis(github: MagicMock, reporter: RecordingReporter) -> None:
    body = "## Analysis\n\n- **Builds on** #421: Reuse the parser discussed in #17."
    delivery = ticket(1, "Feature").model_copy(update={"body": body})

    result = asyncio.run(ReadParentTickets(github, reporter).perform(delivery))

    assert list(result.texts) == [421]
    assert github.issue.get.await_args_list == [call(421)]


def test_builds_on_ignores_paragraphs_under_label(
    github: MagicMock, reporter: RecordingReporter
) -> None:
    body = (
        "## Scope\n\n**Builds on**\n\n- #421: Reuse its parser."
        "\n\nThe alternative in #17 is out of scope."
    )
    delivery = ticket(1, "Feature").model_copy(update={"body": body})

    result = asyncio.run(ReadParentTickets(github, reporter).perform(delivery))

    assert list(result.texts) == [421]
    assert github.issue.get.await_args_list == [call(421)]
