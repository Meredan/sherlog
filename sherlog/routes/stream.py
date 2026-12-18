"""Server-sent events. The generator is the behaviour; the route is only the shell."""

import json
from collections.abc import AsyncIterator, Callable

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from sherlog.events import EventBus, SubscriptionClosed

router = APIRouter()


def _sse(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data, default=str)}\n\n"


async def event_stream(
    bus: EventBus,
    get_status: Callable[[], dict],
    *,
    keepalive_s: float = 15.0,
) -> AsyncIterator[str]:
    """SSE blocks: ``status`` at once, then each published event, and ``: keep-alive``."""
    subscription = bus.subscribe()
    try:
        yield _sse("status", get_status())
        while True:
            try:
                item = await subscription.get(keepalive_s)
            except SubscriptionClosed:
                return
            if item is None:
                yield ": keep-alive\n\n"
            else:
                yield _sse(*item)
    finally:
        subscription.close()


@router.get("/api/stream")
async def stream(request: Request) -> StreamingResponse:
    state = request.app.state
    return StreamingResponse(
        event_stream(state.bus, state.get_status),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )
