"""Ask whether to go back and fix what failed."""

from fugue.core.flow.actions.action import Action
from fugue.core.reporting import Ask
from fugue.errors import FlowStopped


class AskToFix(Action):
    async def perform(self, reason: str, details: str = "") -> str:
        """Say what failed and ask whether to go back to the implementation to fix it.

        Yes goes on. No stops the run, with everything kept. Other lets the person write a note
        for the agent, which is returned (an empty string for a plain yes).
        """
        answer = await self.reporter.ask(
            Ask(
                text=f"{reason}. Continue with fixing?",
                body=details,
                options=("yes", "no"),
                default="yes",
                other="Tell the agent something",
            )
        )
        if answer.other:
            return answer.value
        if answer.value != "yes":
            raise FlowStopped(f"{reason}. Stopped before fixing it.")
        return ""
