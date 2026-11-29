"""The unit's agents, run on the SDKs.

Agents never read a file Fugue wrote for them: everything they are given comes from the tickets,
and what they write goes back to a ticket. The plan is an artifact on the unit's ticket.
"""

import re
from typing import TYPE_CHECKING

from fugue.core.agents import Access, AgentRunner, Job, Prompts, Role
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.agents.codex import CodexAdapter
from fugue.core.agents.mcp import McpServer
from fugue.core.agents.toolsets import BLOCKING, PullTools
from fugue.core.github import Github
from fugue.core.gitops import Commits
from fugue.core.reporting import Reporter
from fugue.core.work.unit.agents import Review, UnitAgents
from fugue.core.work.unit.commit import CommitMessage
from fugue.errors import FlowError
from fugue.models import Ticket

if TYPE_CHECKING:
    from fugue.core.work.unit.state import UnitState

COMPONENT = "Component"
"""The issue field that says which part of the project a ticket changes."""
PLAN_NAME = "plan.md"
"""The name of a unit's plan, and of its artifact on the unit's ticket."""
LOGIC_NAME = "logic.md"
"""The name of an M's logic, an artifact on the M's ticket."""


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
            AgentRunner({"claude": ClaudeAdapter(), "codex": CodexAdapter()}), Prompts(), github
        )

    async def plan(self, state: "UnitState", reporter: Reporter) -> str:
        """Read the ticket and the M's logic and the code, and write the plan on the unit's
        ticket. A plan agent that finds the unit is bigger than sized says so and the run
        stops, because promotion is not built."""
        unit, parent = state.read_ticket, state.read_parent
        worktree = state.worktree
        if worktree is None:
            raise FlowError("there is no worktree for the plan agent to read")
        template = self._prompts.artifact("plan")
        logic = await self._github.artifact.find(parent.number, LOGIC_NAME)
        field = await self._github.field.find(COMPONENT)
        components = field.options if field else ()
        job = Job(
            role=Role.PLAN,
            name="plan",
            instructions=(
                f"{self._prompts.agent(Role.PLAN)}\n\n## The plan template\n\n{template.text}"
                f"{self._component_list(components)}"
            ),
            input=self._plan_input(unit, parent, logic.body if logic else None),
            cwd=worktree.path,
            access=Access.READ_ONLY,
            template=template,
            max_turns=self.PLAN_TURNS,
            timeout=self.PLAN_SECONDS,
            also_accepts=r"\s*PROMOTE\b",
            check=lambda text: self._component_problems(text, components),
        )
        answer = await self._runner.run(job, reporter)
        if answer.lstrip().startswith("PROMOTE"):
            raise FlowError(f"the plan agent says #{unit.number} must be promoted:\n{answer}")
        state.plan = answer
        stored = await self._github.artifact.put(unit.number, PLAN_NAME, answer, type="plan")
        component = self._component(answer)
        if component:
            await self._github.field.set(unit.number, COMPONENT, component)
        body = self._with_details(unit.body, stored.url)
        if body != unit.body:
            await self._github.issue.edit(unit.number, body=body)
        return f"{PLAN_NAME} on #{unit.number} (artifact {stored.number})"

    @staticmethod
    def _component_list(components: tuple[str, ...]) -> str:
        if not components:
            return ""
        names = "\n".join(f"- {name}" for name in components)
        return (
            f"\n\n## The components\n\nThe Component section names exactly one of these:\n\n{names}"
        )

    @staticmethod
    def _component(plan: str) -> str:
        """The component the plan names, or an empty text."""
        found = re.search(r"^## Component\s*\n+(.+)$", plan, re.MULTILINE)
        return found.group(1).strip().strip("`") if found else ""

    @classmethod
    def _component_problems(cls, plan: str, components: tuple[str, ...]) -> list[str]:
        if plan.lstrip().startswith("PROMOTE") or not components:
            return []
        if cls._component(plan) in components:
            return []
        return [f"the Component section must be exactly one of: {', '.join(components)}"]

    @staticmethod
    def _with_details(body: str, link: str) -> str:
        """The ticket's body with its Details section holding the link to the plan."""
        section = f"## Details\n\n{link}\n"
        found = re.search(r"^## Details\s*\n.*?(?=^## |\Z)", body, re.MULTILINE | re.DOTALL)
        if found is None:
            return f"{body.rstrip()}\n\n{section}"
        return f"{body[: found.start()]}{section}{body[found.end() :]}".rstrip() + "\n"

    async def implement(self, state: "UnitState", feedback: str, reporter: Reporter) -> str:
        """Change the code in the worktree and commit it there. The agent reads the plan from the
        unit's ticket, and what it has to fix (a failed gate, a review, the checks, a wrong commit)
        comes with the input. It cannot push: Fugue pushes after the gate."""
        unit, parent, worktree = state.read_ticket, state.read_parent, state.worktree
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

    async def review(self, state: "UnitState", reporter: Reporter) -> Review:
        """Review the unit's commits. The reviewer posts its blocking findings on the pull request
        itself, with Fugue's tools, and ends with its non-blocking ones. What blocks is read back
        from the pull request: the conversations that are still open."""
        unit, worktree, pull = state.read_ticket, state.worktree, state.pull
        if worktree is None or pull is None:
            raise FlowError("there is no pull request to review: the branch has not been pushed")
        plan = await self._github.artifact.find(unit.number, PLAN_NAME)
        token = self._github.config.token.get_secret_value()
        diff = await Commits(worktree.path, token).diff_since(state.base_head)
        state.reviews += 1
        template = self._prompts.review_response()
        job = Job(
            role=Role.REVIEWER,
            name="reviewer" if state.reviews == 1 else f"reviewer {state.reviews}",
            instructions=(
                f"{self._prompts.agent(Role.REVIEWER)}\n\n## The review template\n\n{template.text}"
            ),
            input=self._review_input(unit, plan.body if plan else "", pull.number, diff),
            cwd=worktree.path,
            access=Access.READ_ONLY,
            template=template,
            timeout=self.REVIEW_SECONDS,
            servers=(PullTools.server(self._github.repository.root, pull.number, reviewer=True),),
        )
        answer = await self._runner.run(job, reporter)
        blocking = await self._open_blocking(pull.number)
        return Review(blocking=blocking, non_blocking=self._non_blocking(answer))

    # ----- inside -----

    def _author_tools(self, state: "UnitState") -> tuple[McpServer, ...]:
        """The author's tools on the pull request, once there is one, so the implementation can
        say that a finding is not valid and why."""
        if state.pull is None:
            return ()
        root = self._github.repository.root
        return (PullTools.server(root, state.pull.number, reviewer=False),)

    async def _open_blocking(self, number: int) -> tuple[str, ...]:
        """The blocking findings still open on the pull request, each with its conversation id,
        where it is, what it says and what was said under it."""
        found = []
        for thread in await self._github.review.threads(number):
            if thread.resolved or not thread.comments:
                continue
            if not thread.comments[0].body.startswith(BLOCKING):
                continue
            where = f"{thread.path}:{thread.line}" if thread.line else thread.path
            said = "\n".join(f"  {c.author}: {c.body}" for c in thread.comments)
            found.append(f"[conversation {thread.id}] {where}\n{said}")
        return tuple(found)

    @staticmethod
    def _non_blocking(answer: str) -> tuple[str, ...]:
        """The bullets under the answer's Non-blocking heading."""
        match = re.search(r"^##\s+Non-blocking\s*$(.*?)(?=^##\s|\Z)", answer, re.M | re.S)
        if match is None:
            return ()
        return tuple(
            line[2:].strip() for line in match.group(1).splitlines() if line.startswith("- ")
        )

    @staticmethod
    def _review_input(unit: Ticket, plan: str, number: int, diff: str) -> str:
        shown = (
            diff
            if len(diff) <= SdkUnitAgents.LONGEST_DIFF
            else (
                diff[: SdkUnitAgents.LONGEST_DIFF]
                + "\n... the diff is cut: read the rest with git."
            )
        )
        return (
            f"Review the unit's commits on pull request #{number}.\n\n"
            f"# Ticket #{unit.number}: {unit.title}\n\n{unit.body}\n\n"
            f"# The plan\n\n{plan or 'There is no plan.'}\n\n"
            f"# The unit's changes\n\n```diff\n{shown}\n```\n\n"
            f"The checks have not run yet. Start with `list_threads`.\n"
        )

    @staticmethod
    def _plan_input(unit: Ticket, parent: Ticket, logic: str | None) -> str:
        found = logic or (
            f"There is no `{LOGIC_NAME}` on #{parent.number}. Plan from the ticket and from the "
            f"M ticket above, and say in the plan what you could not find."
        )
        return (
            f"Plan this unit.\n\n# Ticket #{unit.number}: {unit.title}\n\n{unit.body}\n\n"
            f"# The M ticket #{parent.number}: {parent.title}\n\n{parent.body}\n\n"
            f"# The M's logic\n\n{found}\n"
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
        text = (
            f"Implement this unit on the branch `{branch}`.\n\n"
            f"# Ticket #{unit.number}: {unit.title}\n\n{unit.body}\n\n# The plan\n\n{plan}\n\n"
            f"# Commit rules\n\n"
            f"- Every commit's subject starts with `{message.expected}` and is at most "
            f"{message.LONGEST_SUBJECT} characters, with a short title after it.\n"
            f"- The body has `Summary:` (why the commit exists) and, when the commit touches "
            f'more than one thing, `Changes:` with bullets of "what changed: why".\n'
            f"- No `Co-Authored-By` line, and never name an AI tool, model or provider.\n"
            f"- Make small, focused commits. Leave nothing uncommitted.\n"
        )
        if feedback:
            text += f"\n# Fix this\n\n{feedback}\n"
            if pull:
                text += (
                    f"\nThe findings are conversations on pull request #{pull}: read them "
                    f"with `list_threads` and reply with `reply` to one that is not valid.\n"
                )
        return text
