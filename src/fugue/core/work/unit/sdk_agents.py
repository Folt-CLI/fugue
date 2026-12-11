"""The unit's agents, run on the SDKs.

Agents never read a file Fugue wrote for them: everything they are given comes from the tickets,
and what they write goes back to a ticket. The plan is an artifact on the unit's ticket.
"""

import re
from pathlib import Path
from typing import TYPE_CHECKING

from githubkit.exception import RequestError
from httpx import TransportError as LegacyTransportError
from httpx2 import TransportError

from fugue.core.agents import Access, AgentRunner, Job, Prompts, Role
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.agents.codex import CodexAdapter
from fugue.core.agents.mcp import McpServer
from fugue.core.agents.toolsets import (
    BLOCKING,
    UNIT_MARKER,
    PullTools,
    finding_unit,
    latest_named_unit,
)
from fugue.core.flow.sections import Sections
from fugue.core.github import Github
from fugue.core.gitops import Commits, Worktree
from fugue.core.gitops.commits import UNIT_TAG
from fugue.core.reporting import Message, Reporter
from fugue.core.work.size import Size
from fugue.core.work.unit.agents import Review, UnitAgents
from fugue.core.work.unit.commit import CommitMessage
from fugue.core.work.unit.custom_steps import CustomAgentStep
from fugue.core.work.unit.decision import Decision
from fugue.errors import FlowError, GitHubError
from fugue.models import PullRequest, ReviewThread, Ticket

if TYPE_CHECKING:
    from fugue.core.work.batch import Batch
    from fugue.core.work.unit.state import UnitState

PLAN_NAME = "plan.md"
"""The name of a unit's plan, and of its artifact on the unit's ticket."""

PLAN_UNIT_MARKER = re.compile(r"^=== Unit #(\d+) ===\s*$", re.MULTILINE)


class SdkUnitAgents(UnitAgents):
    """The plan, implementation and review agents of a unit, as jobs for the runner.

    agents = SdkUnitAgents.default(github)
    """

    PLAN_TURNS = 20
    PLAN_SECONDS = 600.0
    IMPLEMENT_SECONDS = 1800.0
    REVIEW_SECONDS = 900.0
    LONGEST_DIFF = 60000

    def __init__(self, runner: AgentRunner, prompts: Prompts, github: Github) -> None:
        self._runner = runner
        self._prompts = prompts
        self._github = github

    @classmethod
    def default(cls, github: Github) -> "SdkUnitAgents":
        """The agents with the adapters that exist so far."""
        return cls(
            AgentRunner.configured({"claude": ClaudeAdapter(), "codex": CodexAdapter()}),
            Prompts(),
            github,
        )

    async def plan(self, state: "UnitState", reporter: Reporter) -> str:
        """Read the ticket and the M ticket and the code, and write the plan on the unit's
        ticket. If the plan agent calls for promotion, post its evidence on the ticket before
        stopping the run."""
        unit, parent = state.read_ticket, state.parent
        worktree = state.worktree
        if worktree is None:
            raise FlowError("there is no worktree for the plan agent to read")
        template = self._prompts.artifact("plan")
        state.plans += 1
        job = Job(
            role=Role.PLAN,
            name="plan" if state.plans == 1 else f"plan {state.plans}",
            instructions=(
                f"{self._prompts.agent(Role.PLAN)}\n\n## The plan template\n\n{template.text}"
            ),
            input=self._plan_input(unit, parent),
            cwd=worktree.path,
            access=Access.READ_ONLY,
            template=template,
            max_turns=self.PLAN_TURNS,
            timeout=self.PLAN_SECONDS,
            also_accepts=r"\s*PROMOTE\b",
        )
        answer = await self._runner.run(job, reporter)
        if answer.lstrip().startswith("PROMOTE"):
            await self._post_promotion(unit, answer, reporter)
            raise FlowError(f"the plan agent says #{unit.number} must be promoted:\n{answer}")
        state.plan = answer
        stored = await self._github.artifact.put(unit.number, PLAN_NAME, answer, type="plan")
        return f"{PLAN_NAME} on #{unit.number} (artifact {stored.number})"

    async def plan_batch(
        self, batch: "Batch", parent: Ticket, worktree: Worktree, reporter: Reporter
    ) -> dict[int, str]:
        units = {unit.ticket.number: unit.ticket for unit in batch.units if not unit.continued}
        numbers = ", ".join(f"#{number}" for number in units)
        inputs = [f"Plan these {len(units)} units, in this order: {numbers}."]
        builds_on = [
            f"- #{unit.ticket.number} builds on " + ", ".join(f"#{n}" for n in unit.builds_on)
            for unit in batch.units
            if not unit.continued and unit.builds_on
        ]
        if builds_on:
            inputs.append(
                "\n".join(["Units that build on earlier units of this batch:", *builds_on])
            )
        inputs.append(self._solution_section(parent).rstrip())
        inputs.extend(f"# Ticket #{n}: {unit.title}\n\n{unit.body}" for n, unit in units.items())
        for unit in batch.units:
            if unit.continued:
                ticket = unit.ticket
                plan = await self._github.artifact.find(ticket.number, PLAN_NAME)
                inputs.append(
                    f"# Plan of #{ticket.number}: {ticket.title} (context, already planned)\n\n"
                    f"{plan.body if plan else 'There is no plan.'}"
                )

        template = self._prompts.artifact("plan")

        def sections(answer: str) -> list[tuple[int, str]]:
            parts = PLAN_UNIT_MARKER.split(answer)
            return [
                (int(number), body.strip())
                for number, body in zip(parts[1::2], parts[2::2], strict=True)
            ]

        def check(answer: str) -> list[str]:
            seen: set[int] = set()
            problems: list[str] = []
            for number, section in sections(answer):
                if number not in units:
                    problems.append(f"#{number}: is not a new unit of this batch")
                if number in seen:
                    problems.append(f"#{number}: has more than one section")
                seen.add(number)
                if not section.startswith("PROMOTE"):
                    problems.extend(
                        f"#{number}: {problem}" for problem in template.missing(section)
                    )
            problems.extend(
                f"#{number}: section is missing" for number in units if number not in seen
            )
            return problems

        job = Job(
            role=Role.PLAN,
            name=f"plan {numbers}",
            instructions=(
                f"{self._prompts.agent(Role.PLAN)}\n\n{self._prompts.plan_batch()}"
                f"\n\n## The plan template\n\n{template.text}"
            ),
            input="\n\n".join(inputs),
            cwd=worktree.path,
            access=Access.READ_ONLY,
            max_turns=self.PLAN_TURNS * len(batch.units),
            timeout=self.PLAN_SECONDS * len(batch.units),
            check=check,
            retries=2,
        )
        answer = await self._runner.run(job, reporter)
        plans = dict(sections(answer))
        promotions: list[str] = []
        for number, ticket in units.items():
            section = plans[number]
            if section.startswith("PROMOTE"):
                await self._post_promotion(ticket, section, reporter)
                promotions.append(f"the plan agent says #{number} must be promoted:\n{section}")
        if promotions:
            raise FlowError("\n\n".join(promotions))
        return {number: plans[number] for number in units}

    async def implement(self, state: "UnitState", feedback: str, reporter: Reporter) -> str:
        """Change the code in the worktree and commit it there. The agent reads the plan from the
        unit's ticket. Its input includes any failed custom command, review finding, failed
        pull request check or wrong commit to fix. Fugue pushes after checking the commits."""
        unit, parent, worktree = state.read_ticket, state.parent, state.worktree
        if worktree is None:
            raise FlowError("there is no worktree for the implementation agent to work in")
        plan = await self._github.artifact.find(unit.number, PLAN_NAME)
        if plan is None:
            raise FlowError(f"#{unit.number} has no {PLAN_NAME}: the plan has not been written")
        state.implementations += 1
        token = self._github.config.token.get_secret_value()
        job = Job(
            role=Role.IMPLEMENTATION,
            name="implementation"
            if state.implementations == 1
            else (f"implementation {state.implementations}"),
            instructions=self._prompts.agent(Role.IMPLEMENTATION),
            input=self._implement_input(
                unit,
                plan.body,
                CommitMessage(unit, parent),
                feedback,
                worktree.branch,
                state.pull.number if state.pull else None,
            ),
            cwd=worktree.path,
            access=Access.WORKTREE,
            timeout=self.IMPLEMENT_SECONDS,
            writable=Commits(worktree.path, token).writable_git_paths(worktree.branch),
            servers=self._author_tools(state),
        )
        return await self._runner.run(job, reporter)

    async def implement_batch(
        self,
        batch: "Batch",
        parent: Ticket,
        worktree: Worktree,
        pull: PullRequest | None,
        feedback: str,
        reporter: Reporter,
    ) -> str:
        numbers = ", ".join(f"#{unit.ticket.number}" for unit in batch.units)
        sections = [
            f"Implement these units on the branch `{worktree.branch}`, in order: {numbers}."
        ]
        for unit in batch.units:
            ticket = unit.ticket
            plan = await self._github.artifact.find(ticket.number, PLAN_NAME)
            if plan is None:
                raise FlowError(
                    f"#{ticket.number} has no {PLAN_NAME}: the plan has not been written"
                )
            sections.append(
                self._implement_section(ticket, plan.body, CommitMessage(ticket, parent))
            )

        servers = (
            (PullTools.server(self._github.repository.root, pull.number, reviewer=False),)
            if pull
            else ()
        )
        job = Job(
            role=Role.IMPLEMENTATION,
            name=f"implementation {numbers}",
            instructions=(
                f"{self._prompts.agent(Role.IMPLEMENTATION)}\n\n{self._prompts.implement_batch()}"
            ),
            input="\n\n".join(sections) + self._fix_input(feedback, pull.number if pull else None),
            cwd=worktree.path,
            access=Access.WORKTREE,
            timeout=self.IMPLEMENT_SECONDS * len(batch.units),
            writable=Commits(worktree.path).writable_git_paths(worktree.branch),
            servers=servers,
        )
        return await self._runner.run(job, reporter)

    async def review(self, state: "UnitState", reporter: Reporter) -> Review:
        """Review the unit's commits. The reviewer posts its blocking findings on the pull request
        itself, with Fugue's tools, and ends with its non-blocking ones. What blocks is read back
        from the pull request: the conversations that are still open."""
        unit, worktree, pull = state.read_ticket, state.worktree, state.pull
        if worktree is None or pull is None:
            raise FlowError("there is no pull request to review: the branch has not been pushed")
        plan = await self._github.artifact.find(unit.number, PLAN_NAME)
        token = self._github.config.token.get_secret_value()
        commits = Commits(worktree.path, token)
        diff = (
            await commits.diff_of([commit.sha for commit in state.commits])
            if state.others
            else await commits.diff_since(state.base_head)
        )
        state.reviews += 1
        own_files = await self._own_files(state)
        units = (unit.number,)
        reviewed_before = state.reviews > 1 or bool(
            await self._open_blocking(pull.number, own_files, unit.number)
        )
        template = self._prompts.review_response()
        job = Job(
            role=Role.REVIEWER,
            name="reviewer" if state.reviews == 1 else f"reviewer {state.reviews}",
            instructions=(
                f"{self._prompts.agent(Role.REVIEWER)}\n\n## The review template\n\n{template.text}"
            ),
            input=self._review_input(
                unit,
                plan.body if plan else "",
                pull.number,
                diff,
                state.parent,
                reviewed_before,
                units,
            ),
            cwd=worktree.path,
            access=Access.READ_ONLY,
            template=template,
            timeout=self.REVIEW_SECONDS,
            servers=(
                PullTools.server(
                    self._github.repository.root, pull.number, reviewer=True, units=units
                ),
            ),
        )
        answer = await self._runner.run(job, reporter)
        blocking = await self._open_blocking(pull.number, own_files, unit.number)
        non_blocking = await self._assign_non_blocking(
            self._non_blocking(answer, units), worktree, pull, units
        )
        return Review(blocking=blocking, non_blocking=non_blocking, decision=Decision.parse(answer))

    async def review_batch(
        self,
        batch: "Batch",
        parent: Ticket,
        pull: PullRequest,
        worktree: Worktree,
        base_head: str,
        reporter: Reporter,
    ) -> Review:
        units = tuple(unit.ticket.number for unit in batch.units)
        under_review = ", ".join(
            f"#{unit.ticket.number}" for unit in batch.units if unit.size is not Size.XS
        )
        context = ", ".join(
            f"#{unit.ticket.number}" for unit in batch.units if unit.size is Size.XS
        )
        commits = Commits(worktree.path)
        history = await commits.since(base_head)
        shas = frozenset(commit.sha for commit in history)
        by_unit: dict[int, list[str]] = {unit: [] for unit in units}
        for commit in history:
            tag = UNIT_TAG.match(commit.subject)
            if tag and (number := int(tag[1])) in by_unit:
                by_unit[number].append(commit.sha)

        files: dict[int, frozenset[str]] = {}
        sections = []
        remaining = self.LONGEST_DIFF
        for unit in batch.units:
            ticket = unit.ticket
            own_shas = by_unit[ticket.number]
            files[ticket.number] = await commits.files_since(base_head, shas.difference(own_shas))
            plan = await self._github.artifact.find(ticket.number, PLAN_NAME)
            diff = await commits.diff_of(own_shas)
            shown = self._show_diff(diff, remaining)
            remaining = max(0, remaining - len(diff))
            label = "shown as context" if unit.size is Size.XS else "under review"
            sections.append(
                f"# Ticket #{ticket.number}: {ticket.title} ({label})\n\n{ticket.body}\n\n"
                f"## Plan ({label})\n\n{plan.body if plan else 'There is no plan.'}\n\n"
                f"## Changes ({label})\n\n```diff\n{shown}\n```\n\n"
            )

        earlier_threads = await self._blocking_threads(pull.number)
        previously_reviewed = {finding_unit(thread.comments[0].body) for thread in earlier_threads}
        reviewed_before = ", ".join(f"#{unit}" for unit in units if unit in previously_reviewed)
        prior_review = f"Units reviewed before: {reviewed_before}.\n" if reviewed_before else ""
        context_line = f"Units shown as context: {context}.\n" if context else ""
        template = self._prompts.review_response()
        job = Job(
            role=Role.REVIEWER,
            name="reviewer",
            instructions=(
                f"{self._prompts.agent(Role.REVIEWER)}\n\n## The review template\n\n{template.text}"
            ),
            input=(
                f"Review the batch's commits on pull request #{pull.number}.\n"
                f"Units under review: {under_review}.\n{context_line}{prior_review}\n"
                f"{self._solution_section(parent)}"
                f"{''.join(sections)}"
                "The checks have not run yet. Start with `list_threads`.\n"
            ),
            cwd=worktree.path,
            access=Access.READ_ONLY,
            template=template,
            timeout=self.REVIEW_SECONDS,
            servers=(
                PullTools.server(
                    self._github.repository.root, pull.number, reviewer=True, units=units
                ),
            ),
        )
        answer = await self._runner.run(job, reporter)
        open_findings = await self._batch_blocking(pull.number, files)
        blocking = tuple(
            dict.fromkeys(finding for unit in units for finding in open_findings[unit])
        )
        non_blocking = await self._assign_non_blocking(
            self._non_blocking(answer, units), worktree, pull, units
        )
        owners = {finding: unit for unit in units for finding in open_findings[unit]}
        findings_by_unit = {
            unit: findings
            for unit in units
            if (findings := tuple(f for f in open_findings[unit] if owners[f] == unit))
        }
        return Review(blocking=blocking, non_blocking=non_blocking, by_unit=findings_by_unit)

    async def open_findings(self, state: "UnitState") -> tuple[str, ...]:
        if state.pull is None:
            return ()
        return await self._open_blocking(
            state.pull.number, await self._own_files(state), state.read_ticket.number
        )

    async def _own_files(self, state: "UnitState") -> frozenset[str] | None:
        """The files this unit's commits touch, when the pull request is the M's and so holds
        other units' conversations too. None for a unit with its own pull request, where every
        conversation is its own."""
        if state.parent is None or state.worktree is None:
            return None
        commits = Commits(state.worktree.path, self._github.config.token.get_secret_value())
        return await commits.files_since(state.base_head, state.others)

    async def custom(
        self, state: "UnitState", step: CustomAgentStep, name: str, reporter: Reporter
    ) -> str:
        worktree = state.worktree
        if worktree is None:
            raise FlowError("there is no worktree for the custom agent")
        writes = step.access == "write"
        instructions = (
            "Carry out the custom step in the unit's worktree and report the full result. "
            "Never push or contact GitHub from a command."
        )
        writable: tuple[Path, ...] = ()
        if writes:
            token = self._github.config.token.get_secret_value()
            writable = Commits(worktree.path, token).writable_git_paths(worktree.branch)
            instructions += "\n\n" + self._commit_rules(
                CommitMessage(state.read_ticket, state.parent)
            )
        else:
            instructions += " Work read-only."
        return await self._runner.run(
            Job(
                role=Role.CUSTOM,
                name=name,
                instructions=instructions,
                input=step.instruction,
                cwd=worktree.path,
                access=Access.WORKTREE if writes else Access.READ_ONLY,
                timeout=self.IMPLEMENT_SECONDS if writes else self.REVIEW_SECONDS,
                writable=writable,
            ),
            reporter,
        )

    # ----- inside -----

    async def _post_promotion(self, unit: Ticket, answer: str, reporter: Reporter) -> None:
        first_line, *rest = answer.lstrip().split("\n", 1)
        target = first_line.removeprefix("PROMOTE").strip()
        evidence = rest[0].strip() if rest else ""
        destination = f" to {target}" if target else ""
        body = f"#{unit.number} must be promoted{destination}."
        if evidence:
            body += f"\n\n{evidence}"
        try:
            await self._github.issue.comment(unit.number, body)
        except (GitHubError, RequestError) as error:
            if isinstance(error, RequestError) and not isinstance(
                error.exc, (TransportError, LegacyTransportError)
            ):
                raise
            await reporter.report(
                Message(
                    text=f"Could not post the promotion note on #{unit.number}: {error}",
                    level="warning",
                )
            )

    def _author_tools(self, state: "UnitState") -> tuple[McpServer, ...]:
        """The author's tools on the pull request, once there is one, so the implementation can
        explain why a finding is invalid or does not qualify as blocking."""
        if state.pull is None:
            return ()
        root = self._github.repository.root
        return (PullTools.server(root, state.pull.number, reviewer=False),)

    async def _open_blocking(
        self, number: int, files: frozenset[str] | None = None, unit: int | None = None
    ) -> tuple[str, ...]:
        """The blocking findings still open on the pull request, each with its conversation id,
        where it is, what it says and what was said under it. On a shared pull request, use the
        named unit or, for a finding without a unit, the files the unit touched."""
        found = []
        for thread in await self._blocking_threads(number):
            body = thread.comments[0].body
            if files is not None:
                named_unit = finding_unit(body)
                if named_unit is None and thread.path not in files:
                    continue
                if named_unit is not None and named_unit != unit:
                    continue
            where = f"{thread.path}:{thread.line}" if thread.line else thread.path
            said = "\n".join(f"  {c.author}: {c.body}" for c in thread.comments)
            found.append(f"[conversation {thread.id}] {where}\n{said}")
        return tuple(found)

    async def _blocking_threads(self, number: int) -> list[ReviewThread]:
        return [
            thread
            for thread in await self._github.review.threads(number)
            if not thread.resolved
            and thread.comments
            and thread.comments[0].body.startswith(BLOCKING)
        ]

    async def _batch_blocking(
        self, number: int, files: dict[int, frozenset[str]]
    ) -> dict[int, tuple[str, ...]]:
        return {
            unit: await self._open_blocking(number, paths, unit) for unit, paths in files.items()
        }

    @staticmethod
    def _non_blocking(answer: str, units: tuple[int, ...]) -> tuple[str, ...]:
        """The bullets under the answer's Non-blocking heading."""
        match = re.search(r"^##\s+Non-blocking\s*$(.*?)(?=^##\s|\Z)", answer, re.M | re.S)
        if match is None:
            return ()
        findings = []
        for line in match.group(1).splitlines():
            if not line.startswith("- "):
                continue
            finding = line[2:].strip()
            kind = re.match(r"^\*\*(?:Nit|Gap)\*\*", finding)
            text = finding[kind.end() :].lstrip() if kind else finding
            marker = re.match(UNIT_MARKER, text)
            if units:
                unit = latest_named_unit(marker["units"], units) if marker else None
                if marker:
                    text = text[marker.end() :].lstrip()
                prefix = [kind[0]] if kind else []
                if unit is None and len(units) == 1:
                    unit = units[0]
                if unit is not None:
                    prefix.append(f"(#{unit})")
                finding = " ".join([*prefix, text]).rstrip()
            findings.append(finding)
        return tuple(findings)

    @staticmethod
    async def _assign_non_blocking(
        findings: tuple[str, ...], worktree: Worktree, pull: PullRequest, units: tuple[int, ...]
    ) -> tuple[str, ...]:
        if len(units) <= 1:
            return findings
        commits = Commits(worktree.path)
        assigned = []
        for finding in findings:
            kind = re.match(r"^\*\*(?:Nit|Gap)\*\*\s*", finding)
            text = finding[kind.end() :] if kind else finding
            location = re.search(r"`([^`]+?)(?::([0-9]+))?`", text)
            if not re.match(UNIT_MARKER, text) and location:
                path, line = location.groups()
                unit = await commits.last_unit(
                    worktree.branch, pull.base, path, int(line) if line else None, units
                )
                if unit is not None:
                    prefix = f"{kind[0].strip()} " if kind else ""
                    finding = f"{prefix}(#{unit}) {text}"
            assigned.append(finding)
        return tuple(assigned)

    @staticmethod
    def _review_input(
        unit: Ticket,
        plan: str,
        number: int,
        diff: str,
        parent: Ticket | None,
        reviewed_before: bool,
        units: tuple[int, ...],
    ) -> str:
        prior_review = "This unit has been reviewed before.\n\n" if reviewed_before else ""
        unit_numbers = ", ".join(f"#{number}" for number in units)
        shown = SdkUnitAgents._show_diff(diff, SdkUnitAgents.LONGEST_DIFF)
        return (
            f"Review the unit's commits on pull request #{number}.\n"
            f"Units under review: {unit_numbers}. Name one of them on every finding.\n\n"
            f"{prior_review}"
            f"# Ticket #{unit.number}: {unit.title}\n\n{unit.body}\n\n"
            f"{SdkUnitAgents._solution_section(parent)}"
            f"# The plan\n\n{plan or 'There is no plan.'}\n\n"
            f"# The unit's changes\n\n```diff\n{shown}\n```\n\n"
            f"The checks have not run yet. Start with `list_threads`.\n"
        )

    @staticmethod
    def _solution_section(parent: Ticket | None) -> str:
        if parent is not None:
            solution = Sections.get(parent.body, "Solution")
            if solution and solution.strip():
                return f"# The Solution of the M ticket #{parent.number}\n\n{solution}\n\n"
        return ""

    @staticmethod
    def _show_diff(diff: str, limit: int) -> str:
        if len(diff) <= limit:
            return diff
        return diff[:limit] + "\n... the diff is cut: read the rest with git."

    @staticmethod
    def _plan_input(unit: Ticket, parent: Ticket | None) -> str:
        if parent is None:
            return (
                "Plan this unit. It has no M ticket above it: the ticket is the whole contract.\n\n"
                f"# Ticket #{unit.number}: {unit.title}\n\n{unit.body}\n"
            )
        return (
            f"Plan this unit.\n\n# Ticket #{unit.number}: {unit.title}\n\n{unit.body}\n\n"
            f"# The M ticket #{parent.number}: {parent.title}\n\n{parent.body}\n"
        )

    @staticmethod
    def _commit_rules(message: CommitMessage) -> str:
        return (
            "# Commit rules\n\n"
            f"- Every commit's subject starts with `{message.expected}` and is at most "
            f"{message.LONGEST_SUBJECT} characters, with a short title after it.\n"
            f"- The body has `Summary:` (why the commit exists) and, when the commit touches "
            f'more than one thing, `Changes:` with bullets of "what changed: why".\n'
            f"- No `Co-Authored-By` line, and never name an AI tool, model or provider.\n"
            f"- Make small, focused commits. Leave nothing uncommitted.\n"
        )

    @staticmethod
    def _implement_input(
        unit: Ticket,
        plan: str,
        message: CommitMessage,
        feedback: str,
        branch: str,
        pull: int | None,
    ) -> str:
        return (
            f"Implement this unit on the branch `{branch}`.\n\n"
            + SdkUnitAgents._implement_section(unit, plan, message)
            + SdkUnitAgents._fix_input(feedback, pull)
        )

    @staticmethod
    def _implement_section(unit: Ticket, plan: str, message: CommitMessage) -> str:
        return (
            f"# Ticket #{unit.number}: {unit.title}\n\n{unit.body}\n\n# The plan\n\n{plan}\n\n"
            f"{SdkUnitAgents._commit_rules(message)}"
        )

    @staticmethod
    def _fix_input(feedback: str, pull: int | None) -> str:
        if not feedback:
            return ""
        text = f"\n# Fix this\n\n{feedback}\n"
        if pull:
            text += (
                f"\nThe findings are conversations on pull request #{pull}: read them "
                "with `list_threads` and use `reply` to explain why any finding is invalid "
                "or does not qualify as blocking.\n"
            )
        return text
