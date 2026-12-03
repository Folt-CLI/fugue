"""The bar at the bottom: what the run is doing now."""

from rich.text import Text
from textual.widgets import Static

from fugue.core.flow import RunActivity
from fugue.core.reporting import RunState, StopReason


class StatusBar(Static):
    """Show core's run activity across all pages."""

    def __init__(self) -> None:
        super().__init__("Starting...")

    def show(
        self, activity: RunActivity | None, *, message: str = "", failed: bool = False
    ) -> None:
        state = activity.state if activity is not None else RunState.RUNNING
        reason = activity.stop_reason if activity is not None else None
        line = Text(no_wrap=True, overflow="ellipsis")
        if failed or reason is StopReason.FAILED:
            line.append("✗ Failed", "bold red")
        elif state is RunState.FINISHED:
            line.append("✓ Finished", "bold green")
        elif state is RunState.STOPPED:
            line.append("■ Stopped", "bold yellow")
        else:
            line.append("▶ Running", "bold cyan")

        if activity is not None:
            if activity.held_agents:
                line.append(" · Held: " + ", ".join(activity.held_agents), "bold yellow")
            if activity.conversation_worktree_held:
                line.append(" · Worktree held by conversation", "bold yellow")
            if activity.step is not None:
                if activity.position is not None:
                    line.append(f" · Step {activity.position} of {activity.total_steps}", "dim")
                line.append(f" · {activity.step}")
            working = [
                agent for agent in activity.active_agents if agent not in activity.held_agents
            ]
            if working:
                line.append(" · Working: " + ", ".join(working))
        if reason is StopReason.DECLINED:
            line.append(" · press r to continue", "bold yellow")
        if message:
            line.append(f" · {message.splitlines()[0].removeprefix('Stopped ')}", "dim")
        self.update(line)
