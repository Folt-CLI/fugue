"""The read-only agent that talks with the developer during a run."""

from collections.abc import Callable
from pathlib import Path

from fugue.core.agents.adapter import AgentAdapter
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.agents.conversation import ConversationThread
from fugue.core.agents.job import Access, Job
from fugue.core.agents.prompts import Prompts, Role
from fugue.core.agents.tools import Tool, UserTools
from fugue.core.reporting import Answer, ConversationReporter, Question


class ConversationAgent:
    name = Role.CONVERSATION.value

    def __init__(self, adapter: AgentAdapter | None = None, prompts: Prompts | None = None) -> None:
        self._adapter = adapter or ClaudeAdapter()
        self._prompts = prompts or Prompts()

    async def open(
        self,
        cwd: Path,
        tools: tuple[Tool, ...],
        reporter: ConversationReporter,
        *,
        flow_opened: bool = False,
        run_is_read_only: Callable[[], bool] = lambda: False,
    ) -> ConversationThread:
        class ThreadQuestions:
            async def ask(self, question: Question) -> Answer:
                # The adapter opens the session before the thread starts its first turn.
                return await thread.ask(question)

        questions = UserTools.for_role(
            Role.CONVERSATION, ThreadQuestions(), self.name, flow_opened=flow_opened
        )
        job = Job(
            role=Role.CONVERSATION,
            name=self.name,
            instructions=self._prompts.agent(Role.CONVERSATION),
            input="",
            cwd=cwd,
            access=Access.READ_TOOLS,
            tools=tuple(tool.during_run(run_is_read_only) for tool in (*tools, *questions)),
        )
        thread = await ConversationThread.open(self._adapter, job, reporter, recover=True)
        return thread
