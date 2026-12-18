"""Gate 3: EventBus (guides/phase-3.md)."""

import asyncio

import pytest

from sherlog.events import EventBus, SubscriptionClosed
from tests.conftest import wait_for

pytestmark = [pytest.mark.p3]


async def _collect(subscription, into: list | None = None) -> list:
    items = [] if into is None else into
    async for item in subscription:
        items.append(item)
    return items


async def test_two_subscribers_see_the_same_events_in_order():
    bus = EventBus()
    first, second = bus.subscribe(), bus.subscribe()
    assert bus.subscriber_count == 2
    sent = [("a", {"n": 1}), ("b", {"n": 2}), ("c", {"n": 3})]
    for name, data in sent:
        bus.publish(name, data)
    assert [await first.get(1) for _ in sent] == sent
    collected: list = []
    task = asyncio.create_task(_collect(second, collected))
    await wait_for(lambda: len(collected) == len(sent))
    second.close()
    assert await asyncio.wait_for(task, 2) == sent


async def test_get_returns_none_on_timeout_and_the_subscription_lives_on():
    bus = EventBus()
    subscription = bus.subscribe()
    assert await subscription.get(0.05) is None
    assert subscription.closed is False
    assert bus.subscriber_count == 1
    bus.publish("later", {"n": 1})
    assert await subscription.get(1) == ("later", {"n": 1})


async def test_close_unsubscribes_and_ends_iteration():
    bus = EventBus()
    leaving, staying = bus.subscribe(), bus.subscribe()
    leaving.close()
    leaving.close()
    assert leaving.closed is True
    assert bus.subscriber_count == 1
    bus.publish("a", {})
    assert await staying.get(1) == ("a", {})
    with pytest.raises(SubscriptionClosed):
        await leaving.get(1)


async def test_publish_with_nobody_listening_does_not_raise():
    EventBus().publish("a", {})


async def test_a_full_subscriber_is_dropped_and_does_not_block_the_other():
    bus = EventBus()
    slow, fast = bus.subscribe(), bus.subscribe()
    received = []
    for number in range(250):
        bus.publish("n", {"n": number})
        received.append(await fast.get(1))
    assert received == [("n", {"n": number}) for number in range(250)]
    assert slow.closed is True
    assert fast.closed is False
    assert bus.subscriber_count == 1
    assert await asyncio.wait_for(_collect(slow), 2) == []


async def test_two_hundred_waiting_events_are_still_accepted():
    bus = EventBus()
    subscription = bus.subscribe()
    for number in range(200):
        bus.publish("n", {"n": number})
    assert subscription.closed is False
    bus.publish("n", {"n": 200})
    assert subscription.closed is True
    assert bus.subscriber_count == 0
