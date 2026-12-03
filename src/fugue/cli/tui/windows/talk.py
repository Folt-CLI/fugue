"""The conversation threads and their shared writing box."""

from collections import deque
from collections.abc import Awaitable, Callable

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import ContentSwitcher, Label, Static

from fugue.cli.tui.action.chat import Composer
from fugue.cli.tui.windows.window import Window
from fugue.core.reporting import (
    ConversationEnded,
    ConversationEvent,
    ConversationMessage,
    ConversationMessagesDelivered,
    ConversationOpened,
    ConversationOutput,
    ConversationReply,
)


class ThreadLog(VerticalScroll):
    """A transcript with in-place marks for messages waiting to be delivered."""

    def __init__(self, id: str) -> None:
        super().__init__(id=id)
        self._waiting: deque[tuple[Static, str]] = deque()
        self._output: list[str] = []

    def show_event(self, event: ConversationEvent) -> None:
        match event:
            case ConversationOpened(purpose=purpose):
                self._add(Text(purpose, style="bold"))
            case ConversationMessage(text=text):
                line = self._add(self._message(text, "waiting"))
                self._waiting.append((line, text))
            case ConversationMessagesDelivered(count=count):
                for _ in range(min(count, len(self._waiting))):
                    line, text = self._waiting.popleft()
                    line.update(self._message(text))
            case ConversationOutput(text=text):
                if text.strip():
                    self._output.append(text.strip())
                    self._add(Text(text))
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
                    self._add(Text(remaining))
                if interrupted:
                    self._add(Text("Reply interrupted", style="bold yellow"))
            case ConversationEnded(error=error):
                while self._waiting:
                    line, text = self._waiting.popleft()
                    line.update(self._message(text, "not delivered"))
                self._output.clear()
                self._add(Text(error or "Conversation ended.", style="red" if error else "dim"))

    @staticmethod
    def _message(text: str, mark: str = "") -> Text:
        label = f"You ({mark})" if mark else "You"
        return Text.assemble((label, "bold cyan"), "\n", text)

    def _add(self, text: Text) -> Static:
        following = self.scroll_y >= self.max_scroll_y - 1
        line = Static(text)
        self.mount(line)
        if following:
            self.call_after_refresh(self.scroll_end, animate=False)
        return line


class TalkWindow(Window):
    """Show one conversation thread at a time and keep the composer below its transcript."""

    title = "Talk"
    key = "m"

    def __init__(self, submit: Callable[[str], Awaitable[bool]]) -> None:
        super().__init__()
        self.can_focus = False
        self._logs = ContentSwitcher(id="talk-threads")
        self._threads: dict[str, ThreadLog] = {}
        self.composer = Composer(placeholder="Write a message", id="talk-composer", submit=submit)

    def compose(self) -> ComposeResult:
        yield Label("Conversation agent", id="talk-status", markup=False)
        yield self._logs
        yield self.composer
        yield Static(
            "Enter sends · Ctrl+J adds a line · Ctrl+T interrupts · Ctrl+G ends", classes="hint"
        )

    def focus(self, scroll_visible: bool = True) -> "TalkWindow":
        self.composer.focus(scroll_visible)
        return self

    def select(self, name: str) -> None:
        self._logs.current = self._log(name).id

    def status(self, text: str) -> None:
        self.query_one("#talk-status", Label).update(text)

    def show_event(self, event: ConversationEvent) -> None:
        self._log(event.thread).show_event(event)

    def _log(self, name: str) -> ThreadLog:
        if name not in self._threads:
            log = ThreadLog(f"talk-thread-{len(self._threads)}")
            log.display = False
            self._threads[name] = log
            self._logs.mount(log)
        return self._threads[name]
