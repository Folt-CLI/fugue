"""The screen for Fugue work, run and merge flows."""

import asyncio
from pathlib import Path
from typing import ClassVar

from rich.console import RenderableType
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal
from textual.widgets import Footer, Header, Static, TabbedContent, TabPane

from fugue.cli.tui.action import ActionWindow
from fugue.cli.tui.error_screen import ErrorScreen
from fugue.cli.tui.experiments_screen import ExperimentsScreen
from fugue.cli.tui.form_screen import FormScreen
from fugue.cli.tui.reporter import TuiReporter
from fugue.cli.tui.status import StatusBar
from fugue.cli.tui.windows import (
    AiWindow,
    ChecklistWindow,
    LogWindow,
    StderrWindow,
    StdoutWindow,
    TalkWindow,
    TicketWindow,
    Window,
)
from fugue.cli.views import WorkView
from fugue.core.agents import ConversationThread
from fugue.core.agents.conversation_agent import ConversationAgent
from fugue.core.agents.work_thread import WorkAgentThread
from fugue.core.flow import StepOutline
from fugue.core.reporting import (
    AgentFinished,
    AgentHoldChanged,
    AgentStarted,
    Answer,
    ConversationEnded,
    ConversationEvent,
    ConversationOpened,
    ConversationQuestion,
    Event,
    Form,
    Message,
    OutlineChanged,
    Output,
    PartFinished,
    PartStarted,
    Question,
    RunFinished,
    RunResumed,
    RunStarted,
    RunState,
    RunStopped,
    StatusMoved,
    StepFailed,
    StepFinished,
    StepStarted,
    TicketDetails,
    TicketRead,
    WorktreeReady,
)
from fugue.core.work import DeliveryFlow, RunFlow, Work, WorkResult
from fugue.errors import FlowError, FlowStopped, FugueError

PAGES: tuple[type[Window], ...] = (TicketWindow, StdoutWindow, StderrWindow, AiWindow, TalkWindow)


class WorkApp(App[None]):
    """Runs work or delivery for one ticket and shows it live: the checklist of every step, the
    ticket, logs and Talk, with the run's activity under them.
    A window is shown or hidden with its key; Tab moves between them. A question from the flow
    opens where the developer is working, unless Talk is active.

    The screen stays open when the run ends, so the result can be read; `q` closes it. After
    `run()` returns, `result` or `error` says how it went."""

    CSS_PATH: ClassVar[Path] = Path(__file__).with_name("app.tcss")
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding(ChecklistWindow.key, "toggle_checklist", ChecklistWindow.title),
        *(Binding(page.key, f"show_page('{page.key}')", page.title) for page in PAGES),
        Binding("s", "toggle_parts", "Sub-steps"),
        Binding("H", "move('left')", "Move", key_display="HJKL"),
        Binding("J", "move('down')", "Next page", show=False),
        Binding("K", "move('up')", "Previous page", show=False),
        Binding("L", "move('right')", "Page", show=False),
        Binding("r", "answer", "Answer"),
        Binding("escape", "toggle_question", "Hide the question", show=False),
        Binding("ctrl+t", "interrupt_reply", "Interrupt reply", show=False),
        Binding("ctrl+g", "end_conversation", "End or leave conversation", show=False),
        Binding("ctrl+b", "experiments", "Experiments", show=False),
        Binding("ctrl+r", "resume_work_agent", "Hand back", show=False),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, work: Work | DeliveryFlow | RunFlow, number: int) -> None:
        super().__init__()
        self._work = work
        self._number = number
        self.result: WorkResult | None = None
        self.error: FugueError | None = None
        self.state = RunState.RUNNING
        self.stop_message: str | None = None  # why the run is stopped, while it is
        self._execution: asyncio.Task[None] | None = None
        self._talk_thread: ConversationThread | None = None
        self._talk_opening = False
        self._conversation_status = "Conversation agent"
        self._work_agent: str | None = None
        self._work_thread: WorkAgentThread | None = None
        self._run_question_ready: asyncio.Event | None = None
        self._run_question_notice = Static("Run question waiting · Esc, then r", id="run-question")
        self._run_question_notice.display = False

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="windows"):
            yield ChecklistWindow(self._work.steps())
            with TabbedContent(id="pages", initial=self._pane(TicketWindow)):
                for page in PAGES:
                    with TabPane(self._label(page), id=self._pane(page)):
                        if page is TalkWindow:
                            yield TalkWindow(self._send_talk, self._answer_talk_question)
                        else:
                            yield page()
        yield ActionWindow()
        yield self._run_question_notice
        yield StatusBar()
        yield Footer()

    def on_mount(self) -> None:
        command = "merge" if isinstance(self._work, DeliveryFlow) else "work"
        if isinstance(self._work, RunFlow):
            command = "run"
        self.title = f"fugue {command} #{self._number}"
        self.run_worker(self._run_until_closed(), exit_on_error=False)

    async def _run_until_closed(self) -> None:
        # Textual cancels its workers before unmount. Keep the run available to unmount
        # so core can stop it, wait for the active job's cleanup and close retained sessions.
        self._execution = asyncio.create_task(self._run())
        await asyncio.shield(self._execution)

    async def on_unmount(self) -> None:
        if (execution := self._execution) is None:
            return
        if (run := self._work.current_run) is None:
            execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)
        else:
            message = await run.close_screen(execution)
            self.stop_message = message or self.stop_message
            self.state = run.activity.state

    async def action_answer(self) -> None:
        """Call up the question the run is waiting on, and focus it."""
        if self._run_question_ready is not None:
            self._run_question_ready.set()
        elif (actions := self.query_one(ActionWindow)).waiting:
            self._run_question_notice.display = False
            actions.show()

    async def action_toggle_question(self) -> None:
        """Put a run question away or leave the writing box to use page shortcuts."""
        actions = self.query_one(ActionWindow)
        talk = self.query_one(TalkWindow)
        if talk.has_focus_within:
            self.set_focus(None)
        elif actions.is_open:
            actions.hide()
            self.set_focus(None)
            self._run_question_notice.display = self._talk_active
        elif actions.waiting and not self._talk_active:
            await self.action_answer()

    @property
    def _talk_active(self) -> bool:
        return self.query_one(TabbedContent).active == self._pane(TalkWindow)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Offer keys for the active page and pending questions."""
        if action == "answer":
            return self._run_question_ready is not None or self.query_one(ActionWindow).waiting
        if action in ("interrupt_reply", "end_conversation"):
            return self._talk_active
        if action == "experiments":
            run = self._work.current_run
            return self._talk_active and run is not None and run.experiments is not None
        if action == "resume_work_agent":
            return self._talk_active and self._work_thread is not None and self._work_thread.held
        return True

    async def action_toggle_checklist(self) -> None:
        self.query_one(ChecklistWindow).toggle()

    async def action_toggle_parts(self) -> None:
        """Show or hide the sub-steps of every step in the checklist."""
        self.query_one(ChecklistWindow).toggle_parts()

    async def action_show_page(self, key: str) -> None:
        """Bring the page with this key to the front and focus it, so the arrow keys scroll it."""
        tabs = self.query_one(TabbedContent)
        pane = f"page-{key}"
        if key == TalkWindow.key:
            agent = self.query_one(AiWindow).selected_agent
            if tabs.active == self._pane(AiWindow) and agent is not None:
                run = self._work.current_run
                self._work_agent = agent.name
                self._work_thread = run.connect_work_agent(agent.name) if run is not None else None
                self._activate_talk()
            else:
                self._show_conversation()
            return
        tabs.active = pane
        for page in PAGES:
            if page.key == key:
                self.call_after_refresh(self.query_one(page).focus)

    async def action_move(self, direction: str) -> None:
        """Move the selection with Shift+H J K L: H to the checklist, L to the page in front,
        J and K to the next and previous page."""
        tabs = self.query_one(TabbedContent)
        keys = [page.key for page in PAGES]
        current = keys.index(tabs.active.removeprefix("page-"))
        match direction:
            case "left":
                checklist = self.query_one(ChecklistWindow)
                if checklist.display:
                    checklist.focus()
            case "right":
                await self.action_show_page(keys[current])
            case "down":
                await self.action_show_page(keys[(current + 1) % len(keys)])
            case "up":
                await self.action_show_page(keys[(current - 1) % len(keys)])

    @staticmethod
    def _pane(page: type[Window]) -> str:
        return f"page-{page.key}"

    @staticmethod
    def _label(page: type[Window], *, unseen: bool = False) -> str:
        return f"{page.title} ({page.key}){' •' if unseen else ''}"

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        """A page that comes to the front has been seen."""
        for page in PAGES:
            if self._pane(page) == event.pane.id:
                self.query_one(TabbedContent).get_tab(event.pane.id).label = self._label(page)
        if event.pane.id == self._pane(TalkWindow) and event.tabbed_content.active == event.pane.id:
            self._show_talk()

    def _show_conversation(self) -> None:
        self._work_agent = None
        self._work_thread = None
        self._activate_talk()

    def _activate_talk(self) -> None:
        if self._talk_active:
            self._show_talk()
        else:
            self.query_one(TabbedContent).active = self._pane(TalkWindow)

    def _show_talk(self) -> None:
        talk = self.query_one(TalkWindow)
        talk.select(self._work_agent or ConversationAgent.name)
        self._update_talk_status()
        talk.focus()
        if self._work_agent is None:
            self._connect_talk()

    def _update_talk_status(self) -> None:
        talk = self.query_one(TalkWindow)
        if (name := self._work_agent) is None:
            status = self._conversation_status
            run = self._work.current_run
            if self._talk_thread is not None and run is not None and run.read_only:
                status += " (read-only)"
            hint = talk.conversation_hint
            if run is not None and run.experiments is not None:
                hint += " · Ctrl+B experiments"
            talk.status(status, hint)
        elif (thread := self._work_thread) is None:
            agent = self.query_one(AiWindow).selected_agent
            state = (
                "Failed"
                if agent and agent.name == name and agent.state == "failed"
                else "Unavailable"
            )
            talk.status(f"{name} · {state}", "Ctrl+G leaves")
        else:
            state = thread.state.value.capitalize()
            if thread.read_only:
                state += " (read-only)"
            hint = "Ctrl+G leaves"
            if thread.accepting_messages:
                hint = f"{talk.writing_hint} · {hint}"
            if thread.held:
                hint += " · Ctrl+R or /resume hands back"
            talk.status(f"{name} · {state}", hint)

    def _set_conversation_status(self, text: str) -> None:
        self._conversation_status = text
        if self._work_agent is None:
            self._update_talk_status()

    def _connect_talk(self) -> None:
        if self._talk_thread is None and not self._talk_opening:
            self._talk_opening = True
            self.run_worker(self._open_talk(), exit_on_error=False)

    async def _open_talk(self) -> None:
        try:
            if (run := self._work.current_run) is None:
                self._set_conversation_status("The run has not started.")
                return
            self._set_conversation_status("Opening conversation…")
            self._talk_thread = await run.open_conversation()
            self._set_conversation_status("Conversation agent")
        except FugueError as error:
            self._set_conversation_status(str(error))
        finally:
            self._talk_opening = False

    async def _send_talk(self, text: str, question_id: str | None) -> bool:
        """Submit the current draft, keeping it in the editor while the thread is unavailable."""
        if self._work_agent is not None:
            if text.strip() == "/end":
                await self.action_show_page(AiWindow.key)
                return True
            work_thread = self._work_thread
            if work_thread is None or not work_thread.accepting_messages:
                return False
            await work_thread.send(text)
            return True
        if (thread := self._talk_thread) is None:
            self._connect_talk()
            return False
        if not thread.accepting_messages:
            return False
        if text.strip() == "/end":
            self.run_worker(thread.send(text), exit_on_error=False)
        else:
            await thread.send(text, question_id=question_id)
        return True

    async def _answer_talk_question(self, event: ConversationQuestion, answer: Answer) -> bool:
        if event.thread == ConversationAgent.name and self._talk_thread is not None:
            return await self._talk_thread.answer_question(event.question_id, answer)
        return False

    def action_interrupt_reply(self) -> None:
        thread = self._work_thread if self._work_agent is not None else self._talk_thread
        if thread is not None:
            self.run_worker(thread.interrupt(), exit_on_error=False)

    async def action_end_conversation(self) -> None:
        if self._work_agent is not None:
            await self.action_show_page(AiWindow.key)
        elif (thread := self._talk_thread) is not None:
            self.run_worker(thread.request_end(), exit_on_error=False)

    def action_experiments(self) -> None:
        run = self._work.current_run
        if run is None or (experiments := run.experiments) is None:
            return

        def cancel(number: int | None) -> None:
            if number is not None and not experiments.cancel(number):
                self.notify(f"Experiment #{number} can no longer be cancelled.")

        self.push_screen(ExperimentsScreen(experiments.unfinished), callback=cancel)

    async def action_resume_work_agent(self) -> None:
        if self._work_thread is not None:
            await self._work_thread.resume()

    async def _write(self, page: type[LogWindow], content: RenderableType) -> None:
        """Write to a page, and mark it if it is not the one in front."""
        await self.query_one(page).write(content)
        self._mark(page)

    def _mark(self, page: type[Window]) -> None:
        """Put a dot on a page's tab if it got something while another page is in front."""
        tabs = self.query_one(TabbedContent)
        if tabs.active != self._pane(page):
            tabs.get_tab(self._pane(page)).label = self._label(page, unseen=True)

    async def _run(self) -> None:
        try:
            self.result = await self._work.run(self._number, TuiReporter(self))
        except FlowStopped as stopped:
            self.stop_message = str(stopped)
        except FugueError as error:
            await self._fail(error)
        except Exception as error:  # a worker would swallow this and leave the screen running
            await self._fail(FlowError(f"{type(error).__name__}: {error}"))

    async def _fail(self, error: FugueError) -> None:
        self.error = error
        self.state = RunState.STOPPED
        if self.is_running:
            self._update_activity()
            self._update_talk_status()
            await self._write(StderrWindow, str(error))
            self.push_screen(ErrorScreen(str(error)))

    def _update_activity(self) -> None:
        run = self._work.current_run
        message = str(self.error) if self.error is not None else self.stop_message or ""
        self.query_one(StatusBar).show(
            run.activity if run is not None else None,
            message=message,
            failed=self.error is not None,
        )

    async def show(self, event: Event) -> None:
        """Show one event from the flow in the window it belongs to."""
        checklist = self.query_one(ChecklistWindow)
        if event.state is not None:
            self.state = event.state
        match event:
            case ConversationEvent():
                talk = self.query_one(TalkWindow)
                talk.show_event(event)
                self._mark(TalkWindow)
                if isinstance(event, ConversationOpened):
                    self._show_conversation()
                if isinstance(event, ConversationEnded) and event.thread == ConversationAgent.name:
                    self._talk_thread = None
                    run = self._work.current_run
                    managed = run is not None and run.flow_conversation_agent is not None
                    status = (
                        "Conversation ended" if managed else "Conversation ended · Enter to reopen"
                    )
                    self._set_conversation_status(status)
                elif isinstance(event, ConversationEnded):
                    if event.error:
                        self.query_one(AiWindow).finish(event.thread, failed=True)
                    if event.thread == self._work_agent:
                        self._update_talk_status()
            case RunStarted() if self._talk_active and self._work_agent is None:
                self._connect_talk()
            case StepStarted(step=step):
                checklist.start(step)
            case StepFinished(step=step):
                checklist.finish(step)
            case StepFailed(step=step):
                checklist.fail(step)
            case PartStarted(step=step, part=part):
                checklist.start_part(step, part)
            case PartFinished(step=step, part=part, ok=ok, detail=detail):
                checklist.finish_part(step, part, ok=ok, detail=detail)
            case TicketRead(repository=repository, ticket=ticket):
                await self.query_one(TicketWindow).show(ticket, repository)
            case OutlineChanged(steps=steps):
                checklist.set_outline([StepOutline(s.name, s.parts) for s in steps])
            case TicketDetails(fields=fields):
                await self.query_one(TicketWindow).details(fields)
            case StatusMoved(change=change):
                self.query_one(TicketWindow).set_field(change.field, change.value)
            case WorktreeReady() as ready:
                first, second = WorkView.worktree_lines(
                    ready.path,
                    ready.branch,
                    ready.base,
                    new_branch=ready.new_branch,
                    reused=ready.reused,
                )
                await self._write(StdoutWindow, Text.from_markup(f"{first}\n{second}"))
            case Message(text=text, level="warning"):
                await self._write(StderrWindow, text)
            case Message(text=text):
                await self._write(StdoutWindow, text)
            case Output(stream="stdout", text=text):
                await self._write(StdoutWindow, text)
            case Output(stream="stderr", text=text):
                await self._write(StderrWindow, text)
            case AgentStarted(agent=agent, role=role):
                await self.query_one(AiWindow).start(agent, role)
                self._mark(AiWindow)
            case AgentFinished(agent=agent, failed=failed):
                self.query_one(AiWindow).finish(agent, failed=failed)
                if agent == self._work_agent:
                    self._update_talk_status()
            case AgentHoldChanged(agent=agent) if agent == self._work_agent:
                self._update_talk_status()
            case Output(stream="ai", text=text, agent=agent):
                await self.query_one(AiWindow).write(agent, text)
                self._mark(AiWindow)
            case RunStopped(message=message):
                self.stop_message = message
                self._update_talk_status()
            case RunResumed():
                self.stop_message = None
            case RunFinished():
                self._update_talk_status()
        if isinstance(
            event,
            RunStarted
            | RunStopped
            | RunResumed
            | RunFinished
            | StepStarted
            | StepFinished
            | StepFailed
            | OutlineChanged
            | AgentStarted
            | AgentFinished
            | AgentHoldChanged
            | ConversationEvent,
        ):
            self._update_activity()

    async def ask(self, question: Question) -> Answer:
        """Stop the flow until the person has answered. A form opens its own window; every other
        kind of question is asked in the window at the bottom."""
        returning_to = self.focused
        deferred = self._talk_active
        try:
            if deferred:
                ready = self._run_question_ready = asyncio.Event()
                self._run_question_notice.display = True
                self.refresh_bindings()
                await ready.wait()
                self._run_question_ready = None
                self._run_question_notice.display = False
                returning_to = self.focused or returning_to
            if isinstance(question, Form):
                answer = await self.push_screen_wait(FormScreen(question))
                if returning_to is not None and returning_to.is_attached:
                    returning_to.focus()
            else:
                answer = await self.query_one(ActionWindow).ask(
                    question, returning_to=returning_to, open_held=deferred
                )
        finally:
            self._run_question_ready = None
            self._run_question_notice.display = False
            self.refresh_bindings()
        shown = Text.assemble((f"{question.text} ", "dim"), (answer.text or "(nothing)", "bold"))
        await self._write(StdoutWindow, shown)
        return answer
