"""The agent that talks with the developer during a run."""

from collections.abc import Callable
from pathlib import Path

from fugue.core.agents.adapter import AgentAdapter
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.agents.conversation import ConversationSave, ConversationThread, EndCheck
from fugue.core.agents.job import Access, Job
from fugue.core.agents.prompts import Prompts, Role
from fugue.core.agents.tools import QuestionReporter, Record, Tool, UserTools
from fugue.core.agents.toolsets import ConversationPullTools
from fugue.core.github import Github
from fugue.core.reporting import Answer, ConversationReporter, Question
from fugue.models import PullRequest


class ConversationAgent:
    name = Role.CONVERSATION.value
    role = Role.CONVERSATION

    def __init__(
        self,
        adapter: AgentAdapter | None = None,
        prompts: Prompts | None = None,
        *,
        record: Record | None = None,
        save: ConversationSave | None = None,
        before_end: EndCheck | None = None,
    ) -> None:
        self._adapter = adapter or ClaudeAdapter()
        self._prompts = prompts or Prompts()
        self._record = record
        self._save = save
        self._before_end = before_end

    async def open(
        self,
        cwd: Path,
        tools: tuple[Tool, ...],
        reporter: ConversationReporter,
        *,
        flow_owns_conversation: Callable[[], bool] = lambda: False,
        run_is_read_only: Callable[[], bool] = lambda: False,
        github: Github | None = None,
        current_pull: Callable[[], PullRequest | None] = lambda: None,
        flow_tools: Callable[[QuestionReporter], tuple[Tool, ...]] | None = None,
    ) -> ConversationThread:
        class ThreadQuestions:
            async def ask(self, question: Question) -> Answer:
                # The adapter opens the session before the thread starts its first turn.
                return await thread.ask(question)

        port = ThreadQuestions()
        extra_tools = flow_tools(port) if flow_tools is not None else ()
        questions = UserTools.for_role(
            self.role,
            port,
            self.name,
            flow_owns_conversation=flow_owns_conversation,
            record=self._record,
        )
        pull_tools = (
            ConversationPullTools(
                github, current_pull, port.ask, reporter, self.name, run_is_read_only
            ).tools()
            if github is not None and self.role is Role.CONVERSATION
            else ()
        )
        job = Job(
            role=self.role,
            name=self.name,
            instructions=self._prompts.agent(self.role),
            input="",
            cwd=cwd,
            access=Access.READ_TOOLS,
            tools=tuple(
                tool.during_run(run_is_read_only)
                for tool in (*tools, *questions, *pull_tools, *extra_tools)
            ),
        )
        thread = await ConversationThread.open(
            self._adapter, job, reporter, recover=True, save=self._save, before_end=self._before_end
        )
        return thread


class QuestionConversationAgent(ConversationAgent):
    role = Role.QUESTION
