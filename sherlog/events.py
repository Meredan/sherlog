"""In-process event bus for live updates (guides/phase-3.md).

``publish`` is not thread-safe. Call it from the event loop. A full subscriber is
closed and removed so one slow client cannot block the others.
"""

import asyncio

_CLOSED = object()


class SubscriptionClosed(Exception):
    """``Subscription.get`` raises this after the subscriber was dropped."""


class Subscription:
    def __init__(self, bus: "EventBus", maxsize: int = 200):
        self._bus = bus
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self) -> tuple[str, dict]:
        item = await self._queue.get()
        if item is _CLOSED:
            raise StopAsyncIteration
        return item

    async def get(self, timeout: float) -> tuple[str, dict] | None:
        """Next event, or ``None`` when ``timeout`` seconds pass with none waiting."""
        try:
            item = await asyncio.wait_for(self._queue.get(), timeout)
        except TimeoutError:
            return None
        if item is _CLOSED:
            raise SubscriptionClosed
        return item

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._bus._subscriptions.discard(self)
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(_CLOSED)


class EventBus:
    def __init__(self, maxsize: int = 200):
        self._maxsize = maxsize
        self._subscriptions: set[Subscription] = set()

    @property
    def subscriber_count(self) -> int:
        return len(self._subscriptions)

    def subscribe(self) -> Subscription:
        subscription = Subscription(self, self._maxsize)
        self._subscriptions.add(subscription)
        return subscription

    def publish(self, name: str, data: dict) -> None:
        """Queue ``(name, data)`` for every subscriber. Never blocks."""
        for subscription in list(self._subscriptions):
            try:
                subscription._queue.put_nowait((name, data))
            except asyncio.QueueFull:
                subscription.close()
