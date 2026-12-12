"""The conflicted files and their histories on both sides of the merge."""

from collections.abc import Sequence
from dataclasses import dataclass

from fugue.core.flow import TicketContext
from fugue.core.gitops.commits import Commits, SideCommit
from fugue.core.work.delivery.answers import AnswerSource, SettledDecision, decision_key


@dataclass(frozen=True)
class ResolverInput:
    files: tuple[str, ...]
    ours: tuple[SideCommit, ...]
    theirs: tuple[SideCommit, ...]
    context: TicketContext | None = None
    answers: tuple[SettledDecision, ...] = ()
    findings: tuple[str, ...] = ()

    @classmethod
    async def gather(
        cls,
        commits: Commits,
        base: str,
        files: Sequence[str],
        *,
        context: TicketContext | None = None,
        answers: tuple[SettledDecision, ...] = (),
        findings: tuple[str, ...] = (),
        merge: str | None = None,
    ) -> "ResolverInput":
        ours, theirs = await commits.sides(base, files, merge=merge)
        return cls(tuple(files), tuple(ours), tuple(theirs), context, answers, findings)

    def render(self) -> str:
        files = "\n".join(f"- {path}" for path in self.files) or "No conflicted files"
        sections = [f"# Conflicted files\n\n{files}"]
        for name, commits in (("The branch", self.ours), ("The base branch", self.theirs)):
            sections.append(f"# {name}")
            if not commits:
                sections.append("No commits touch these files on this side")
            for commit in commits:
                sections.append(f"## {commit.subject}")
                if commit.body:
                    sections.append(commit.body)
                diff = commit.diff.rstrip("\n")
                sections.append(f"```diff\n{diff}\n```")
        if self.context is not None:
            sections.append("# Tickets you asked for")
            for number, extract in self.context.extracts.items():
                sections.append(f"# Ticket #{number}\n\n{extract or 'no Summary or constraints'}")
            sections.extend(f"#{number} could not be read" for number in self.context.unreadable)
        if self.answers:
            sections.append("# Decisions already answered")
            latest_answers = {decision_key(answer.question): answer for answer in self.answers}
            for answer in latest_answers.values():
                sections.append(
                    f"Question: {answer.question}\nAnswer: {answer.choice or answer.answer}"
                )
                if answer.source is AnswerSource.TICKET:
                    sections.append(f"Source: ticket #{answer.ticket}\nQuote: {answer.quote}")
                else:
                    sections.append("Source: the developer")
        if self.findings:
            sections.append("# Blocking findings to fix")
            sections.append("\n".join(f"- {finding}" for finding in self.findings))
        return "\n\n".join(sections)
