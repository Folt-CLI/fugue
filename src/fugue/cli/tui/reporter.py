"""Hands a flow's events and questions to the Textual app."""

from typing import TYPE_CHECKING

from fugue.cli.conversation import ConversationPrompt
from fugue.core.reporting import (
    Answer,
    ConversationQuestion,
    ConversationReply,
    Event,
    Question,
    Reporter,
)

if TYPE_CHECKING:
    from fugue.cli.tui.app import WorkApp


class TuiReporter(Reporter):
    """The reporter a flow gets when it runs inside the app. It only forwards: the app
    decides how every event and question looks."""

    can_hold = True
    keep_work_sessions = True

    def __init__(self, app: "WorkApp") -> None:
        self._app = app

    @property
    def can_converse(self) -> bool:
        return True

    async def read_conversation(self, event: ConversationQuestion | ConversationReply) -> str:
        return (await self.ask(ConversationPrompt.for_event(event))).value

    async def report(self, event: Event) -> None:
        if self._app.is_running:
            await self._app.show(event)

    async def ask(self, question: Question) -> Answer:
        return await self._app.ask(question)
