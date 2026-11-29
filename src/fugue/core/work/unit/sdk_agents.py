"""The unit's agents, run on the SDKs.

Agents never read a file Fugue wrote for them: everything they are given comes from the tickets,
and what they write goes back to a ticket. The plan is an artifact on the unit's ticket.
"""

from typing import TYPE_CHECKING

from fugue.core.agents import Access, AgentRunner, Job, Prompts, Role
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.agents.codex import CodexAdapter
from fugue.core.github import Github
from fugue.core.gitops import Commits
from fugue.core.reporting import Reporter
from fugue.core.work.unit.agents import Review, UnitAgents
from fugue.core.work.unit.commit import CommitMessage
from fugue.errors import FlowError
from fugue.models import Ticket

if TYPE_CHECKING:
    from fugue.core.work.unit.state import UnitState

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
        job = Job(
            role=Role.PLAN,
            name="plan",
            instructions=(
                f"{self._prompts.agent(Role.PLAN)}\n\n## The plan template\n\n{template.text}"
            ),
            input=self._plan_input(unit, parent, logic.body if logic else None),
            cwd=worktree.path,
            access=Access.READ_ONLY,
            template=template,
            max_turns=self.PLAN_TURNS,
            timeout=self.PLAN_SECONDS,
            also_accepts=r"\s*PROMOTE\b",
        )
        answer = await self._runner.run(job, reporter)
        if answer.lstrip().startswith("PROMOTE"):
            raise FlowError(f"the plan agent says #{unit.number} must be promoted:\n{answer}")
        state.plan = answer
        stored = await self._github.artifact.put(unit.number, PLAN_NAME, answer, type="plan")
        return f"{PLAN_NAME} on #{unit.number} (artifact {stored.number})"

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
                unit, plan.body, CommitMessage(unit, parent), feedback, worktree.branch
            ),
            cwd=worktree.path,
            access=Access.WORKTREE,
            timeout=self.IMPLEMENT_SECONDS,
            writable=Commits(worktree.path, token).writable_git_paths(worktree.branch),
        )
        return await self._runner.run(job, reporter)

    async def review(self, state: "UnitState", reporter: Reporter) -> Review:
        raise FlowError("the reviewer is not built yet")

    # ----- inside -----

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
        unit: Ticket, plan: str, message: CommitMessage, feedback: str, branch: str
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
        return text
