"""Review the delivery's local merge commit and its settlement record."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from pydantic import BaseModel, ConfigDict

from fugue.core.agents import Access, AgentRunner, Job, Prompts, Role
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.agents.codex import CodexAdapter
from fugue.core.flow.sections import Sections
from fugue.core.gitops import Commits, Worktree
from fugue.core.reporting import Reporter
from fugue.core.work.delivery.answers import AnswerSource, SettledDecision, decision_key
from fugue.core.work.delivery.record import SettlementRecord
from fugue.core.work.unit.decision import Decision
from fugue.errors import AgentError, FlowError


class MergeReview(BaseModel):
    model_config = ConfigDict(frozen=True)

    blocking: tuple[str, ...]
    decision: Decision | None

    @classmethod
    def parse(cls, answer: str) -> Self:
        section = (Sections.get(answer, "Blocking") or "").strip()
        if not section or Sections.count(answer, "Blocking") != 1:
            raise AgentError("The reviewer must provide a single non-empty ## Blocking section")
        blocking = (
            ()
            if section.removesuffix(".").casefold() == "none"
            else tuple(
                line.strip().removeprefix("- ") for line in section.splitlines() if line.strip()
            )
        )
        return cls(blocking=blocking, decision=Decision.parse(answer))


@dataclass(frozen=True)
class MergeReviewInput:
    record: SettlementRecord
    recommendations: dict[str, str]
    diff: str
    files: tuple[str, ...]
    earlier: tuple[tuple[str, SettlementRecord, str], ...]

    @classmethod
    async def gather(
        cls,
        commits: Commits,
        sha: str,
        files: Sequence[str],
        settled: Sequence[SettledDecision],
        *,
        branch: str,
    ) -> Self:
        record = SettlementRecord.parse(await commits.message(sha))
        if record is None:
            raise FlowError(f"The merge commit {sha[:7]} has no readable settlement record")
        recommendations = {
            decision_key(answer.question): answer.recommended
            for answer in settled
            if answer.source is AnswerSource.TICKET and answer.recommended is not None
        }
        earlier = []
        review_files = dict.fromkeys(files)
        for prior in await commits.earlier_unpublished_merges(sha, branch):
            prior_record = SettlementRecord.parse(await commits.message(prior))
            if prior_record is None:
                continue
            paths = tuple(path for path, _ in prior_record.files)
            earlier.append((prior, prior_record, await commits.merge_diff(prior, paths)))
            review_files.update(dict.fromkeys(paths))
        paths = tuple(review_files)
        return cls(
            record, recommendations, await commits.merge_diff(sha, paths), paths, tuple(earlier)
        )

    def render(self) -> str:
        records = [record for _, record, _ in self.earlier] + [self.record]
        current = {
            decision_key(decision.question): decision
            for record in records
            for decision in record.decisions
        }
        sections: list[str] = []
        for sha, record, diff in self.earlier:
            sections.extend(
                (f"# Earlier local resolution {sha[:7]}", record.render(), self._diff_block(diff))
            )
        if self.earlier:
            sections.append("# Current merge commit")
        sections.append(self.record.render())
        for record in records:
            for decision in record.decisions:
                if decision.source is not AnswerSource.TICKET:
                    continue
                lines = [
                    f"Decision: {decision.question}",
                    f"Answered by: ticket #{decision.ticket}",
                    f"Settled: {decision.settled}",
                    f"Quote: {decision.quote}",
                ]
                key = decision_key(decision.question)
                if current[key] is not decision:
                    lines.append(f"Superseded answer. Current choice: {current[key].settled}")
                if record is self.record:
                    recommended = self.recommendations.get(key)
                    if recommended is not None and recommended != decision.settled:
                        lines.append(f"The resolver recommended: {recommended}")
                sections.append("\n".join(lines))
        sections.append(f"# Merge diff\n\n{self._diff_block(self.diff)}")
        return "\n\n".join(sections)

    @staticmethod
    def _diff_block(diff: str) -> str:
        trimmed = diff.rstrip("\n")
        return f"```diff\n{trimmed}\n```"


class MergeReviewer(ABC):
    @abstractmethod
    async def run(
        self, worktree: Worktree, input: str, attempt: int, reporter: Reporter
    ) -> MergeReview:
        """Review the merge commit without editing the worktree."""


class SdkMergeReviewer(MergeReviewer):
    REVIEW_SECONDS = 1800.0

    def __init__(self, runner: AgentRunner, prompts: Prompts) -> None:
        self._runner = runner
        self._prompts = prompts

    @classmethod
    def default(cls) -> Self:
        return cls(
            AgentRunner.configured({"claude": ClaudeAdapter(), "codex": CodexAdapter()}), Prompts()
        )

    async def run(
        self, worktree: Worktree, input: str, attempt: int, reporter: Reporter
    ) -> MergeReview:
        template = self._prompts.review_response()
        job = Job(
            role=Role.REVIEWER,
            name="reviewer" if attempt == 1 else f"reviewer {attempt}",
            instructions=(
                f"{self._prompts.agent(Role.REVIEWER)}\n\n"
                f"{self._prompts.review_resolution()}\n\n"
                f"## The review template\n\n{template.text}"
            ),
            input=input,
            cwd=worktree.path,
            access=Access.READ_ONLY,
            template=template,
            timeout=self.REVIEW_SECONDS,
        )
        return MergeReview.parse(await self._runner.run(job, reporter))
