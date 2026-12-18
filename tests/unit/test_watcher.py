"""Gate 6: the watcher tails a file and opens incidents (guides/phase-6.md)."""

import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest

from sherlog.config import Settings
from sherlog.events import EventBus
from sherlog.store import Store
from sherlog.watcher import Watcher
from tests.conftest import wait_for

pytestmark = [pytest.mark.p6]


class _Sink:
    def __init__(self):
        self.ids: list[str] = []

    def enqueue(self, incident_id: str) -> None:
        self.ids.append(incident_id)


def _settings(tmp_path, **overrides) -> Settings:
    values = dict(
        _env_file=None,
        log_dir=tmp_path / "logs",
        data_dir=tmp_path / "data",
        source_dir=None,
        samples_dir=tmp_path / "samples",
        watch_file="fleet.log",
        watch_poll_s=0.05,
        watch_silence_s=0.05,
        watch_debounce_s=0.05,
        watch_cooldown_s=30,
        llm_api_key="test",
        llm_model="fake",
    )
    values.update(overrides)
    settings = Settings(**values)
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings


def _watcher(settings: Settings) -> tuple[Watcher, Store, _Sink]:
    store = Store(settings.data_dir)
    store.load()
    watcher = Watcher(settings, store, EventBus(), _Sink())
    return watcher, store, watcher._worker


def _path(settings: Settings):
    return settings.log_dir / settings.watch_file


def _info(number: int) -> str:
    second = number % 60
    return f"2026-12-18 09:00:{second:02d},000 INFO  [support-agent] healthy {number}\n"


def _error(second: int, message: str = "Ticket failed", *, kind: str = "type") -> str:
    """One ERROR event. ``kind`` selects the exception so fingerprints differ."""
    if kind == "value":
        return (
            f"2026-12-18 10:00:{second:02d},000 ERROR [research-agent] {message}\n"
            "Traceback (most recent call last):\n"
            '  File "/app/fleet/agents/research.py", line 27, in _compose\n'
            "    temperature = float(value)\n"
            "ValueError: could not convert string to float: '0,7'\n"
        )
    return (
        f"2026-12-18 10:00:{second:02d},000 ERROR [support-agent] {message}\n"
        "Traceback (most recent call last):\n"
        '  File "/app/fleet/tools/crm.py", line 2, in shipping_city\n'
        '    return customer["address"]["city"]\n'
        "TypeError: 'NoneType' object is not subscriptable\n"
    )


def _warn() -> str:
    return (
        "2026-12-18 10:00:01,000 WARN  [fleet.db] Connection leak detection triggered for conn-1\n"
        "Stack (most recent call last):\n"
        '  File "/app/fleet/db.py", line 10, in acquire\n'
        "    raise RuntimeError('nope')\n"
    )


async def _until(watcher: Watcher, predicate, timeout: float = 2.0):
    async def poll():
        await watcher.poll_once()
        return predicate()

    return await wait_for(poll, timeout=timeout)


async def _quiet(watcher: Watcher, store: Store, seconds: float = 0.3) -> None:
    """Poll through a debounce window and insist nothing was opened."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        await watcher.poll_once()
        assert store.list() == []
        await asyncio.sleep(0.02)


def _lead_before_error(excerpt: str) -> int:
    lines = excerpt.split("\n")
    return next(index for index, line in enumerate(lines) if " ERROR " in line)


async def test_appended_error_has_thirty_lines_of_lead(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, sink = _watcher(settings)
    path = _path(settings)
    path.write_text("".join(_info(number) for number in range(1, 41)))
    await watcher.poll_once()

    with path.open("a", encoding="utf-8") as handle:
        handle.write(_error(50, "boom") + _info(99))
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)

    assert len(store.list()) == 1
    assert incident.origin == "watch"
    assert incident.scenario_id is None
    assert incident.occurrences == 1
    assert _lead_before_error(incident.excerpt) == 30
    assert incident.excerpt_start_line == 11
    assert sink.ids == [incident.id]
    assert "TypeError" in incident.title


async def test_lead_is_shorter_at_the_start_of_the_file(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    await watcher.poll_once()
    _path(settings).write_text(_info(1) + _info(2) + _error(3) + _info(4))
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    assert _lead_before_error(incident.excerpt) == 2
    assert incident.excerpt_start_line == 1


async def test_twenty_identical_errors_are_one_incident(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, sink = _watcher(settings)
    await watcher.poll_once()
    body = "".join(_error(second) for second in range(1, 21)) + _info(59)
    _path(settings).write_text(body)
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    assert len(store.list()) == 1
    assert incident.occurrences == 20
    assert sink.ids == [incident.id]

    with _path(settings).open("a", encoding="utf-8") as handle:
        handle.write(_error(21) + _info(58))
    await _until(watcher, lambda: store.get(incident.id).occurrences == 21)
    assert len(store.list()) == 1


async def test_two_different_errors_open_two_incidents(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    await watcher.poll_once()
    _path(settings).write_text(_error(1) + _error(2, kind="value") + _info(3))
    await _until(watcher, lambda: len(store.list()) == 2)
    titles = {incident.title for incident in store.list()}
    assert any("TypeError" in title for title in titles)
    assert any("ValueError" in title for title in titles)


async def test_same_error_after_the_cooldown_is_a_new_incident(tmp_path):
    settings = _settings(tmp_path, watch_cooldown_s=30)
    watcher, store, _sink = _watcher(settings)
    await watcher.poll_once()
    path = _path(settings)
    path.write_text(_error(1) + _info(2))
    first = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    first.last_seen = datetime.now(UTC) - timedelta(seconds=settings.watch_cooldown_s + 5)
    store.update(first)

    with path.open("a", encoding="utf-8") as handle:
        handle.write(_error(3) + _info(4))
    await _until(watcher, lambda: len(store.list()) == 2)
    assert {incident.occurrences for incident in store.list()} == {1}


async def test_a_manual_incident_does_not_absorb_a_watched_error(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    await watcher.poll_once()
    path = _path(settings)
    path.write_text(_error(1) + _info(2))
    first = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    first.origin = "paste"
    store.update(first)

    with path.open("a", encoding="utf-8") as handle:
        handle.write(_error(3) + _info(4))
    await _until(watcher, lambda: len(store.list()) == 2)
    assert {incident.origin for incident in store.list()} == {"paste", "watch"}


async def test_warn_alone_opens_nothing(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    await watcher.poll_once()
    _path(settings).write_text(_warn() + _info(2))
    await _quiet(watcher, store)


async def test_a_stacktrace_split_across_two_writes_is_one_event(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    await watcher.poll_once()
    path = _path(settings)
    path.write_text(
        "2026-12-18 10:00:01,000 ERROR [support-agent] Ticket failed\n"
        "Traceback (most recent call last):\n"
        '  File "/app/fleet/tools/crm.py", line 2, in shipping_city\n'
    )
    await watcher.poll_once()
    assert store.list() == []
    with path.open("a", encoding="utf-8") as handle:
        handle.write(
            '    return customer["address"]["city"]\nTypeError: \'NoneType\' object is not subscriptable\n'
        )
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    assert len(store.list()) == 1
    assert incident.occurrences == 1
    assert "TypeError" in incident.excerpt
    assert "shipping_city" in incident.excerpt


async def test_a_partial_line_waits_for_its_newline(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    await watcher.poll_once()
    path = _path(settings)
    path.write_text("2026-12-18 10:00:01,000 ERROR [support-agent] Ticket failed")
    await _quiet(watcher, store, seconds=0.2)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n" + _info(2))
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    assert "Ticket failed" in incident.excerpt


async def test_truncating_the_file_does_not_hide_the_next_error(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    path = _path(settings)
    path.write_text(_error(1, "old") + _info(2))
    await watcher.poll_once()
    await _quiet(watcher, store)

    path.write_text("")
    await watcher.poll_once()
    path.write_text(_error(3, "after-truncate", kind="value") + _info(4))
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    assert "ValueError" in incident.title
    assert "TypeError" not in incident.title


async def test_replacing_the_file_is_detected_by_inode(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    path = _path(settings)
    path.write_text("".join(_info(number) for number in range(1, 80)))
    await watcher.poll_once()
    previous_inode = path.stat().st_ino
    previous_size = path.stat().st_size
    path.unlink()
    # The error sits at the start. Padding keeps the file longer than the old offset, so a reader
    # that only rewound on shrink would seek past the error and see INFO lines.
    path.write_text(_error(1, "replaced", kind="value") + "".join(_info(number) for number in range(1, 120)))
    assert path.stat().st_ino != previous_inode
    assert path.stat().st_size > previous_size
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    assert "ValueError" in incident.title


async def test_a_missing_file_is_picked_up_when_it_appears(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    await watcher.poll_once()
    await watcher.poll_once()
    assert store.list() == []
    _path(settings).write_text(_error(1) + _info(2))
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    assert incident.excerpt_start_line == 1
    assert incident.origin == "watch"


async def test_errors_already_in_the_file_at_start_are_ignored(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    path = _path(settings)
    path.write_text(_error(1, "old") + _info(2))
    await watcher.poll_once()
    await _quiet(watcher, store)

    with path.open("a", encoding="utf-8") as handle:
        handle.write(_error(3, "new", kind="value") + _info(4))
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    assert len(store.list()) == 1
    assert "ValueError" in incident.title


async def test_title_and_excerpt_are_redacted(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    await watcher.poll_once()
    _path(settings).write_text(
        "2026-12-18 10:00:01,000 ERROR [support-agent] login failed password=hunter2\n" + _info(2)
    )
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    assert "hunter2" not in incident.title
    assert "hunter2" not in incident.excerpt
    assert "[REDACTED]" in incident.excerpt


async def test_mark_trigger_sets_origin_and_scenario(tmp_path):
    settings = _settings(tmp_path)
    watcher, store, _sink = _watcher(settings)
    await watcher.poll_once()
    watcher.mark_trigger("missing-address", replay=True)
    _path(settings).write_text(_error(1) + _info(2))
    incident = await _until(watcher, lambda: store.list()[0] if store.list() else None)
    assert incident.origin == "replay"
    assert incident.scenario_id == "missing-address"


async def test_run_forever_continues_after_a_poll_error(tmp_path):
    settings = _settings(tmp_path, watch_poll_s=0.01)
    watcher, _store, _sink = _watcher(settings)
    calls = {"n": 0}
    original = watcher.poll_once

    async def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("disk")
        await original()

    watcher.poll_once = flaky
    task = asyncio.create_task(watcher.run_forever())
    try:
        await wait_for(lambda: calls["n"] >= 2, timeout=2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
