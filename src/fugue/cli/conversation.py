"""Render a turn in a flow's conversation as a free-text prompt."""

from fugue.core.reporting import Ask, Chat, ConversationQuestion, ConversationReply, Form, Select


class ConversationPrompt:
    @staticmethod
    def for_event(event: ConversationQuestion | ConversationReply) -> Chat:
        if isinstance(event, ConversationReply):
            body = event.text
            if event.interrupted:
                body += "\n\n[Interrupted]"
        else:
            question = event.question
            sections = [question.body, ConversationPrompt._question_text(question)]
            if isinstance(question, Form):
                sections.extend(
                    ConversationPrompt._question_text(field) for field in question.fields
                )
            body = "\n\n".join(section for section in sections if section)
        return Chat(text="Reply (/end to finish)", body=body, asked_by=event.thread)

    @staticmethod
    def _question_text(question: Ask | Select | Chat | Form) -> str:
        if isinstance(question, Ask | Select):
            choices = "\n".join(f"- {option}" for option in question.options)
            return f"{question.text}\n\n{choices}"
        return question.text
