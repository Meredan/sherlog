"""Gate 3: SSE blocks from event_stream. The HTTP route is not read here (testing.md rule 11)."""

import asyncio
import json
from datetime import UTC, datetime

import pytest
from fastapi.routing import iter_route_contexts

from sherlog.events import EventBus
from sherlog.main import create_app
from sherlog.routes.stream import event_stream

pytestmark = [pytest.mark.p3]

STATUS = {"llm": {"configured": True, "model": "m", "reachable": True}, "voice": {"enabled": False}}


async def _next(stream) -> str:
    return await asyncio.wait_for(anext(stream), 2)


def _parse(block: str) -> tuple[str, dict]:
    assert block.endswith("\n\n"), repr(block)
    lines = block[:-2].split("\n")
    assert len(lines) == 2, repr(block)
    assert lines[0].startswith("event: ")
    assert lines[1].startswith("data: ")
    return lines[0].removeprefix("event: "), json.loads(lines[1].removeprefix("data: "))


async def test_status_comes_first_then_a_published_event():
    bus = EventBus()
    stream = event_stream(bus, lambda: STATUS)
    try:
        assert _parse(await _next(stream)) == ("status", STATUS)
        payload = {"id": "inc_00000001", "title": "two\nlines"}
        bus.publish("incident.created", payload)
        assert _parse(await _next(stream)) == ("incident.created", payload)
    finally:
        await stream.aclose()


async def test_non_json_values_are_stringified():
    bus = EventBus()
    stream = event_stream(bus, lambda: STATUS)
    try:
        await _next(stream)
        bus.publish("incident.updated", {"last_seen": datetime(2026, 11, 15, 10, 0, tzinfo=UTC)})
        name, data = _parse(await _next(stream))
        assert name == "incident.updated"
        assert data["last_seen"].startswith("2026-11-15")
    finally:
        await stream.aclose()


async def test_keep_alive_then_a_later_event():
    bus = EventBus()
    stream = event_stream(bus, lambda: STATUS, keepalive_s=0.05)
    try:
        await _next(stream)
        assert await _next(stream) == ": keep-alive\n\n"
        bus.publish("incident.updated", {"id": "inc_00000001"})
        assert _parse(await _next(stream)) == ("incident.updated", {"id": "inc_00000001"})
    finally:
        await stream.aclose()


async def test_aclose_unsubscribes():
    bus = EventBus()
    stream = event_stream(bus, lambda: STATUS)
    await _next(stream)
    assert bus.subscriber_count == 1
    await stream.aclose()
    assert bus.subscriber_count == 0


async def test_a_full_queue_ends_the_generator():
    bus = EventBus()
    stream = event_stream(bus, lambda: STATUS)
    await _next(stream)
    for number in range(201):
        bus.publish("incident.updated", {"n": number})
    with pytest.raises(StopAsyncIteration):
        await _next(stream)
    assert bus.subscriber_count == 0


def test_stream_route_is_registered_and_not_called(settings_tmp):
    app = create_app(settings_tmp)
    paths = {getattr(route, "path", None) for route in app.routes}
    paths |= {context.path for context in iter_route_contexts(app.routes)}
    assert "/api/stream" in paths


async def test_app_state_bus_and_get_status_feed_the_generator(app_client):
    state = app_client.app.state
    assert isinstance(state.bus, EventBus)
    status = state.get_status()
    stream = event_stream(state.bus, state.get_status)
    try:
        name, data = _parse(await _next(stream))
        assert name == "status"
        assert set(data) == set(status)
    finally:
        await stream.aclose()
    assert state.bus.subscriber_count == 0
