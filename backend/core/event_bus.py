"""Central async EventBus decoupling trading modules from WebSocket clients."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from adapters.models import FeedEvent
from core.database import Database


class EventBus:
    """Fan-out event bus that persists durable events and broadcasts to WS listeners."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._subscribers: set[asyncio.Queue[FeedEvent]] = set()

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    async def emit(self, event: FeedEvent, persist: bool) -> None:
        """Persist event when requested and deliver to all connected subscribers."""
        if persist:
            await self._db.save_event(event)
        stale: list[asyncio.Queue[FeedEvent]] = []
        for queue in self._subscribers:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                stale.append(queue)
        for queue in stale:
            self._subscribers.discard(queue)

    async def subscribe(self) -> AsyncIterator[FeedEvent]:
        """Yield events for a single WebSocket client until disconnect."""
        queue: asyncio.Queue[FeedEvent] = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self._subscribers.discard(queue)
