"""The conversation threads and their shared writing box."""

import re
from collections import deque
from collections.abc import Awaitable, Callable
from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.events import Click
from textual.geometry import Region, Size
from textual.markup import escape
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import ContentSwitcher, Label, Static
from textual.widgets.text_area import Edit, EditResult

from fugue.cli.tui.action import Action, AskAction, FormAction, SelectAction
from fugue.cli.tui.action.chat import Composer
from fugue.cli.tui.windows.window import Window
from fugue.cli.views.markdown import MarkdownBody
from fugue.core.reporting import (
    Answer,
    Ask,
    ConversationAnswer,
    ConversationEnded,
    ConversationEvent,
    ConversationMessage,
    ConversationMessagesDelivered,
    ConversationOpened,
    ConversationOutput,
    ConversationQuestion,
    ConversationReply,
    Form,
    Select,
    ToolAction,
)
from fugue.core.reporting.questions import WRITE_CONFIRMATION


class TalkComposer(Composer):
    """Keep the question shown when the current draft began."""

    def __init__(
        self,
        submit: Callable[[str, str | None], Awaitable[bool]],
        shown_question_id: Callable[[], str | None],
    ) -> None:
        self.draft_question_id: str | None = None
        self._shown_question_id = shown_question_id

        async def send(text: str) -> bool:
            return await submit(text, self.draft_question_id)

        super().__init__(placeholder="Write a message", id="talk-composer", submit=send)

    def edit(self, edit: Edit) -> EditResult:
        if not self.text and edit.text:
            question_id = self._shown_question_id()
            if question_id != self.draft_question_id:
                # Undo must not restore an older draft with the new question's ID.
                self.history.clear()
            self.draft_question_id = question_id
        return super().edit(edit)


class ThreadQuestion(Vertical):
    """A question and its controls stay in the transcript after it is resolved."""

    def __init__(
        self,
        event: ConversationQuestion,
        submit: Callable[[ConversationQuestion, Answer], Awaitable[bool]],
    ) -> None:
        super().__init__()
        self._event = event
        self._submit = submit
        self._shown_size = Size(0, 0)
        self._shown_rows: set[int] = set()
        self._status = Static("Choose an answer or write a reply below.", classes="hint")
        self._action: AskAction | SelectAction | FormAction | None = None
        match event.question:
            case Ask() as question:
                self._action = AskAction(question)
            case Select() as question:
                self._action = SelectAction(question)
            case Form() as question:
                self._action = FormAction(question)
            case _:
                self._status.update("Write a reply below.")

    def compose(self) -> ComposeResult:
        question = self._event.question
        yield Static(Text(question.text, style="bold"))
        if question.body:
            yield Static(MarkdownBody(question.body))
        if self._action is not None:
            yield self._action
        yield self._status

    def render_lines(self, crop: Region) -> list[Strip]:
        lines = super().render_lines(crop)
        size = self.region.size
        if self.screen.is_current and crop.width == size.width:
            if size != self._shown_size:
                self._shown_size = size
                self._shown_rows.clear()
            # Tall questions can be read in sections. Count only the rows drawn in view.
            self._shown_rows.update(range(crop.y, crop.bottom))
        return lines

    @property
    def was_shown(self) -> bool:
        return (
            self._shown_size == self.region.size
            and len(self._shown_rows) == self._shown_size.height
            and self._shown_size.height > 0
        )

    async def on_action_answered(self, event: Action.Answered) -> None:
        event.stop()
        if self.disabled or await self._submit(self._event, event.answer):
            return
        if not self.disabled and self._action is not None:
            self._action.allow_retry()
            self._status.update("Answer not accepted. Edit your answer or write a reply below.")

    def resolve(self, answer: Answer | None) -> None:
        self.disabled = True
        if answer is None:
            status = "Declined" if WRITE_CONFIRMATION in self._event.question.tags else "Unanswered"
            self._status.update(Text(status, style="bold yellow"))
        else:
            self._status.update(
                Text.assemble(("You", "bold cyan"), "\n", answer.text or "(nothing selected)")
            )


class DeveloperMessage(Static):
    """A developer message in a box, with a mark until it has been delivered."""

    def __init__(self, text: str) -> None:
        super().__init__(Text(text))
        self.mark("waiting")

    def mark(self, mark: str = "") -> None:
        self.border_title = f"You ({mark})" if mark else "You"


class AgentReply(Static):
    """What an agent wrote, as Markdown in a box titled with its name."""

    def __init__(self, agent: str, text: str) -> None:
        super().__init__(MarkdownBody(text))
        self.border_title = escape(agent)


class ToolBox(Vertical, can_focus=True):
    """A tool action: one line until a click or Enter opens its input and result."""

    # A click leaves the focus where it is, so the developer can go on writing.
    FOCUS_ON_CLICK = False
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "open_or_close", "Open or close", show=False)
    ]
    CONTROL: ClassVar[re.Pattern[str]] = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
    NO_RESULT: ClassVar[str] = "There is no result: the turn ended before the tool returned."

    def __init__(self, action: ToolAction) -> None:
        super().__init__()
        self._action = action
        self._title = Static(self._heading(opened=False), classes="tool-title")
        self._reveal = False

    def compose(self) -> ComposeResult:
        yield self._title
        yield self._part("Input", self._action.input)
        result = self._action.result
        if result is None:
            yield self._part("Result", self.NO_RESULT)
        else:
            yield self._part("Result", result or "(no output)")

    def on_click(self, event: Click) -> None:
        event.stop()
        self.action_open_or_close()

    def action_open_or_close(self) -> None:
        log = self.parent
        assert isinstance(log, VerticalScroll)
        following = log.scroll_y >= log.max_scroll_y - 1
        self.toggle_class("-open")
        opened = self.has_class("-open")
        self._title.update(self._heading(opened=opened))
        # A developer reading older lines keeps the scroll position.
        self._reveal = opened and following

    def on_resize(self) -> None:
        # The new height is known only once the box has been laid out.
        log = self.parent
        if self._reveal and isinstance(log, VerticalScroll):
            self._reveal = False
            tall = self.outer_size.height > log.size.height
            log.scroll_to_widget(self, animate=False, top=tall)

    def _heading(self, *, opened: bool) -> Content:
        mark = "▼" if opened else "▶"
        return Content(f"{mark} {self._plain(self._action.title)}")

    @classmethod
    def _part(cls, title: str, text: str) -> Static:
        part = Static(Content(cls._plain(text)), classes="tool-part")
        part.border_title = title
        return part

    @classmethod
    def _plain(cls, text: str) -> str:
        """Command output without the terminal's colour and control codes."""
        plain = Text.from_ansi(text.replace("\r\n", "\n")).plain
        return cls.CONTROL.sub("", plain)  # such as a code the cut broke in two


class ThreadLog(VerticalScroll):
    """A transcript with in-place marks for messages waiting to be delivered."""

    def __init__(
        self, id: str, submit_answer: Callable[[ConversationQuestion, Answer], Awaitable[bool]]
    ) -> None:
        super().__init__(id=id)
        self._submit_answer = submit_answer
        self._waiting: deque[DeveloperMessage] = deque()
        self._questions: dict[str, ThreadQuestion] = {}
        self._output: list[str] = []

    @property
    def question_id(self) -> str | None:
        for question_id, question in self._questions.items():
            if self.screen.can_view_partial(question) and question.was_shown:
                return question_id
        return None

    def show_event(self, event: ConversationEvent, composer: Composer) -> None:
        match event:
            case ConversationOpened(purpose=purpose):
                self._note(Text(purpose, style="bold"))
            case ConversationMessage(text=text):
                message = DeveloperMessage(text)
                self._add(message)
                self._waiting.append(message)
            case ConversationMessagesDelivered(count=count):
                for _ in range(min(count, len(self._waiting))):
                    self._waiting.popleft().mark()
            case ConversationOutput(tool=ToolAction() as action):
                self._add(ToolBox(action))
            case ConversationOutput(text=text, notice=True):
                self._note(Text(text))
            case ConversationOutput(text=text):
                if text.strip():
                    self._output.append(text.strip())
                    self._add(AgentReply(event.thread, text))
            case ConversationQuestion(question_id=question_id):
                question = ThreadQuestion(event, self._submit_answer)
                self._questions[question_id] = question
                following = self.scroll_y >= self.max_scroll_y - 1
                self.mount(question)
                if following:
                    self.call_after_refresh(
                        self.scroll_to_widget, question, top=True, animate=False
                    )
            case ConversationAnswer(question_id=question_id, answer=answer):
                if (resolved := self._questions.pop(question_id, None)) is not None:
                    if resolved.has_focus_within:
                        composer.focus()
                    resolved.resolve(answer)
            case ConversationReply(text=text, interrupted=interrupted):
                # The final reply can include blocks already shown as they arrived.
                remaining = text.strip()
                if remaining in self._output:
                    remaining = ""
                else:
                    for block in self._output:
                        if remaining == block or remaining.startswith(block + "\n\n"):
                            remaining = remaining[len(block) :].lstrip()
                self._output.clear()
                if remaining:
                    self._add(AgentReply(event.thread, remaining))
                if interrupted:
                    self._note(Text("Reply interrupted"), "talk-warning")
            case ConversationEnded(error=error):
                while self._waiting:
                    self._waiting.popleft().mark("not delivered")
                self._output.clear()
                self._note(Text(error or "Conversation ended.", style="red" if error else "dim"))

    def _note(self, text: Text, style: str = "") -> None:
        """A line about the thread itself, outside any box."""
        self._add(Static(text, classes=f"talk-note {style}"))

    def _add(self, widget: Widget) -> None:
        following = self.scroll_y >= self.max_scroll_y - 1
        self.mount(widget)
        if following:
            self.call_after_refresh(self.scroll_end, animate=False)


class TalkWindow(Window):
    """Show one conversation thread at a time and keep the composer below its transcript."""

    title = "Talk"
    key = "m"
    writing_hint = "Enter sends · Ctrl+J adds a line · Ctrl+T interrupts"
    conversation_hint = f"{writing_hint} · Ctrl+G ends"

    def __init__(
        self,
        submit: Callable[[str, str | None], Awaitable[bool]],
        submit_answer: Callable[[ConversationQuestion, Answer], Awaitable[bool]],
    ) -> None:
        super().__init__()
        self.can_focus = False
        self._logs = ContentSwitcher(id="talk-threads")
        self._threads: dict[str, ThreadLog] = {}
        self._selected: str | None = None
        self._drafts: dict[str, tuple[str, str | None]] = {}
        self._submit_answer = submit_answer
        self.composer = TalkComposer(submit, self._shown_question_id)

    def compose(self) -> ComposeResult:
        yield Label("Conversation agent", id="talk-status", markup=False)
        yield self._logs
        yield self.composer
        yield Static(self.conversation_hint, id="talk-hint", classes="hint")

    def focus(self, scroll_visible: bool = True) -> "TalkWindow":
        self.composer.focus(scroll_visible)
        return self

    def select(self, name: str) -> None:
        if self._selected == name:
            return
        if self._selected is not None:
            self._drafts[self._selected] = self.composer.text, self.composer.draft_question_id
        self._selected = name
        self._logs.current = self._log(name).id
        text, question_id = self._drafts.pop(name, ("", None))
        self.composer.load_text(text)
        self.composer.draft_question_id = question_id

    def status(self, text: str, hint: str = conversation_hint) -> None:
        self.query_one("#talk-status", Label).update(text)
        self.query_one("#talk-hint", Static).update(hint)

    def show_event(self, event: ConversationEvent) -> None:
        self._log(event.thread).show_event(event, self.composer)

    def _shown_question_id(self) -> str | None:
        if (
            self._selected is not None
            and self.screen.is_current
            and all(widget.display for widget in self.ancestors_with_self)
        ):
            return self._threads[self._selected].question_id
        return None

    def _log(self, name: str) -> ThreadLog:
        if name not in self._threads:
            log = ThreadLog(f"talk-thread-{len(self._threads)}", self._submit_answer)
            log.display = False
            self._threads[name] = log
            self._logs.mount(log)
        return self._threads[name]
