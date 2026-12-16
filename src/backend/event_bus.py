"""SQLite-persisted, sequence-numbered event log and SSE fan-out bus.

Every published event is written to SQLite `stream_events` with a monotonically increasing
sequence number (`seq`) before fan-out. Subscribers connect via Server-Sent Events (SSE) and
resume cleanly from any prior sequence via the HTTP `Last-Event-ID` header without gap races.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from backend.database import WebStore
from backend.models import StreamEventRecord


def format_sse(record: StreamEventRecord) -> str:
    """Serialize one `StreamEventRecord` into an RFC-compliant SSE frame."""
    envelope = {
        "seq": record.seq,
        "channel": record.channel,
        "type": record.event_type,
        "created_at": record.created_at,
        **record.payload,
    }
    data = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    return f"id: {record.seq}\nevent: {record.event_type}\ndata: {data}\n\n"


def parse_last_event_id(header_value: str | None, query_value: int | None = None) -> int:
    """Resolve the starting sequence cursor from `Last-Event-ID` header or query fallback."""
    if header_value is not None:
        raw = header_value.strip()
        if raw.isdigit():
            return int(raw)
    if query_value is not None and query_value >= 0:
        return query_value
    return 0


class EventBus:
    """Persisted, sequence-numbered SSE event log and live subscriber fan-out.

    Channels:
    - `"global"`: fleet updates, session status changes, decision events, system preferences
    - `"orchestrator"`: live streaming output, tool calls, and messages from the orchestrator
    - `"session:<id>"`: all `fugue.core.reporting.Event`s for one session
    """

    def __init__(self, store: WebStore | None = None) -> None:
        self._store = store
        self._ephemeral_seq = 0
        self._subscribers: dict[str, set[asyncio.Queue[StreamEventRecord]]] = defaultdict(set)

    @asynccontextmanager
    async def subscribe(self, channel: str) -> AsyncIterator[asyncio.Queue[StreamEventRecord]]:
        queue: asyncio.Queue[StreamEventRecord] = asyncio.Queue(maxsize=512)
        self._subscribers[channel].add(queue)
        try:
            yield queue
        finally:
            self._subscribers[channel].discard(queue)
            if not self._subscribers[channel]:
                self._subscribers.pop(channel, None)

    async def publish(self, channel: str, message: dict[str, Any]) -> StreamEventRecord:
        event_type = str(message.get("type") or "message")
        if self._store is not None:
            record = await self._store.append_stream_event(channel, event_type, dict(message))
        else:
            self._ephemeral_seq += 1
            record = StreamEventRecord(
                seq=self._ephemeral_seq,
                channel=channel,
                event_type=event_type,
                payload=dict(message),
                created_at="",
            )

        subscribers = tuple(self._subscribers.get(channel, ()))
        for queue in subscribers:
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with suppress(asyncio.QueueFull):
                queue.put_nowait(record)
        return record

    async def stream_sse(
        self,
        channel: str,
        *,
        last_event_id: int = 0,
        heartbeat_seconds: float = 20.0,
        max_events: int | None = None,
    ) -> AsyncIterator[str]:
        """Stream persisted backlog + live SSE frames with zero gap race.

        Subscribes to the live channel BEFORE reading SQLite backlog, then deduplicates queued
        items whose `seq <= seen_seq` so bursts occurring during replay are never dropped.
        """
        emitted = 0
        async with self.subscribe(channel) as queue:
            seen_seq = max(0, last_event_id)
            if self._store is not None:
                backlog = await self._store.list_stream_events(
                    channel, after_seq=seen_seq, limit=1000
                )
                for item in backlog:
                    seen_seq = max(seen_seq, item.seq)
                    yield format_sse(item)
                    emitted += 1
                    if max_events is not None and emitted >= max_events:
                        return

            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item.seq <= seen_seq:
                    continue
                seen_seq = item.seq
                yield format_sse(item)
                emitted += 1
                if max_events is not None and emitted >= max_events:
                    return
