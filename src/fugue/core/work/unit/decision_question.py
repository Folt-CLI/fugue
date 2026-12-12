"""Ask the developer a decision raised by an agent."""

from fugue.core.reporting import DECISION, Ask, Chat, Reporter
from fugue.core.work.unit.decision import Decision
from fugue.errors import FlowStopped


async def ask_decision(
    reporter: Reporter,
    decision: Decision,
    stop_message: str,
    *,
    additional_stop_choice: str | None = None,
) -> tuple[str, bool]:
    question: Ask | Chat
    if decision.malformed:
        question = Chat(
            text=decision.question or "Decision for the developer",
            body=decision.body,
            tags=(DECISION,),
        )
    else:
        detail = [f"Recommended: {decision.recommended}. {decision.reason}".strip()]
        if decision.constraint is not None:
            detail.append(f"This touches constraint C{decision.constraint} of the M.")
        question = Ask(
            text=decision.question,
            body="\n\n".join(detail),
            options=(*decision.choices, "Stop"),
            default=decision.recommended or "",
            other="Write an answer",
            tags=(DECISION,),
        )
    answer = await reporter.ask(question)
    if (
        isinstance(question, Ask)
        and not answer.other
        and answer.value in ("Stop", additional_stop_choice)
    ):
        raise FlowStopped(stop_message)
    text = answer.value
    recommended = not decision.malformed and not answer.other and text == decision.recommended
    return text, recommended
