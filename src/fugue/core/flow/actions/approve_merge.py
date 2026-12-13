"""Ask the developer to approve the head of a pull request and record the decision."""

from collections.abc import Sequence
from string import punctuation
from urllib.parse import quote

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.check_ready_to_merge import ReadyToMerge
from fugue.core.reporting import Ask
from fugue.errors import FlowStopped
from fugue.models import PullRequest, Ticket

MARKDOWN_ESCAPES = str.maketrans({character: f"\\{character}" for character in punctuation})


def markdown_text(value: str) -> str:
    return " ".join(value.splitlines()).translate(MARKDOWN_ESCAPES)


class ApproveMerge(Action):
    PARTS = (
        "Read the merge commit message",
        "Read the review conversations",
        "Read the Dispositions of closed tickets",
        "Record the developer's approval",
    )

    async def perform(
        self,
        pull: PullRequest,
        ready: ReadyToMerge,
        tickets: Sequence[tuple[Ticket, str]],
        *,
        left_out: Sequence[Ticket],
        disposition_field: str,
        resolution: Sequence[str] = (),
    ) -> str:
        url = quote(pull.url, safe=":/%?#[]@!$&'*+,;=")
        body = [
            f"Pull request [#{pull.number}]({url}) {markdown_text(pull.title)}",
            "",
            f"Base branch {markdown_text(pull.base)}",
            "",
            f"Head commit {markdown_text(ready.sha)}",
        ]
        if ready.checks.waited:
            body.extend(("", "**Checks**", ""))
            body.extend(
                f"- {markdown_text(check.name)} — {check.outcome}" for check in ready.checks.checks
            )
        else:
            body.extend(("", "No checks appeared."))

        async with self.part(self.PARTS[1]):
            conversations = await self.github.review.threads(pull.number)
        unresolved = [thread for thread in conversations if not thread.resolved]
        if unresolved:
            body.extend(("", "**Unresolved review conversations**", ""))
            for thread in unresolved:
                location = thread.path if thread.line is None else f"{thread.path}:{thread.line}"
                entry = f"- {markdown_text(location)}"
                if thread.comments:
                    comment = thread.comments[0]
                    excerpt = "".join(comment.body.splitlines()[:1])
                    entry += f" — {markdown_text(comment.author)} — {markdown_text(excerpt)}"
                body.append(entry)
        else:
            body.extend(("", "No unresolved review conversations."))

        if resolution:
            body.extend(("", *resolution))

        if tickets:
            body.extend(("", "**Tickets and Dispositions**", ""))
            async with self.part(self.PARTS[2]):
                for ticket, disposition in tickets:
                    if ticket.state == "closed":
                        item = await self.github.project.item(
                            ticket.number, columns=(disposition_field,)
                        )
                        kept = next(
                            (
                                value
                                for key, value in item.fields.items()
                                if key.casefold() == disposition_field.casefold()
                            ),
                            None,
                        )
                        if kept:
                            disposition = f"{kept} (kept)"
                    reference = markdown_text(self._reference(ticket))
                    body.append(f"- {reference} — {markdown_text(disposition)}")

        if left_out:
            body.extend(("", "**Units left out**", ""))
            body.extend(f"- {markdown_text(self._reference(ticket))}" for ticket in left_out)

        answer = await self.reporter.ask(
            Ask(text="Approve the merge?", body="\n".join(body), default="no")
        )
        if answer.value != "yes":
            raise FlowStopped(f"Pull request #{pull.number} was left open.")

        async with self.part(self.PARTS[3]):
            await self.github.pr.comment(
                pull.number,
                f"The developer approved the merge of head `{ready.sha}` into `{pull.base}`.",
            )
        return ready.sha
