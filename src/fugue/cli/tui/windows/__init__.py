"""The windows of the work screen. Each one is a `Window`."""

from fugue.cli.tui.windows.ai import AiWindow
from fugue.cli.tui.windows.checklist import ChecklistWindow
from fugue.cli.tui.windows.log import LogWindow, StderrWindow, StdoutWindow
from fugue.cli.tui.windows.talk import TalkWindow
from fugue.cli.tui.windows.ticket import TicketWindow
from fugue.cli.tui.windows.window import Window

__all__ = [
    "AiWindow",
    "ChecklistWindow",
    "LogWindow",
    "StderrWindow",
    "StdoutWindow",
    "TalkWindow",
    "TicketWindow",
    "Window",
]
