"""Show unfinished experiments and let the developer choose one to cancel."""

from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Footer, Label, OptionList
from textual.widgets.option_list import Option

from fugue.core.work.question.experiments import UnfinishedExperiment


class ExperimentsScreen(ModalScreen[int | None]):
    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "close", "Back")]

    def __init__(self, experiments: tuple[UnfinishedExperiment, ...]) -> None:
        super().__init__()
        self._experiments = experiments

    def compose(self) -> ComposeResult:
        with Vertical(id="experiments-window"):
            if self._experiments:
                yield Label("Choose an experiment to cancel.")
                yield OptionList(
                    Option("Back"),
                    *(
                        Option(
                            Text(f"#{entry.number} · {entry.status} · {entry.what}"),
                            id=str(entry.number),
                            disabled=entry.status == "Cancelling",
                        )
                        for entry in self._experiments
                    ),
                )
            else:
                yield Label("No running or queued experiments.")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#experiments-window").border_title = "Experiments"

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(int(event.option_id) if event.option_id is not None else None)

    def action_close(self) -> None:
        self.dismiss()
