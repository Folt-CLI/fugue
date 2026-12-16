"""In-process pub/sub event bus for live WebSocket fan-out across global and per-session feeds."""

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any


class EventBus:
    """Broadcasts JSON-serializable envelopes to WebSocket subscribers.

    Channels:
    - `"global"`: fleet updates, session status changes, pending questions, system telemetry
    - `"orchestrator"`: live streaming tokens, tool cards, and messages from the Orchestrator
    - `"session:<id>"`: all `fugue.core.reporting.Event`s for one session
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    @asynccontextmanager
    async def subscribe(self, channel: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=512)
        self._subscribers[channel].add(queue)
        try:
            yield queue
        finally:
            self._subscribers[channel].discard(queue)
            if not self._subscribers[channel]:
                self._subscribers.pop(channel, None)

    async def publish(self, channel: str, message: dict[str, Any]) -> None:
        subscribers = tuple(self._subscribers.get(channel, ()))
        for queue in subscribers:
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with suppress(asyncio.QueueFull):
                queue.put_nowait(message)
