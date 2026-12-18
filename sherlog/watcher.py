"""Tail one log file and open an incident when an ERROR burst settles (guides/phase-6.md)."""

import asyncio
import logging
import os
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sherlog.config import Settings
from sherlog.events import EventBus
from sherlog.logparse import fingerprint, is_entry_start, parse_lines, split_lines, title_for
from sherlog.models import Incident, IncidentSummary, LogEvent, new_incident_id
from sherlog.redact import redact
from sherlog.store import Store

logger = logging.getLogger(__name__)

LEAD_LINES = 30
EXCERPT_MAX_LINES = 80
TAIL_LINES = 200
MARK_S = 20.0


@dataclass
class _Hit:
    event: LogEvent
    lines: list[tuple[int, str]]


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment


class Watcher:
    """One poll is ``poll_once``. ``run_forever`` calls it and keeps going after an error.

    The first poll of an existing file jumps to the end (those lines are context only). A file
    that appears later is read from the start: that is how replay, which creates the file, is seen.
    """

    def __init__(self, settings: Settings, store: Store, bus: EventBus, worker, *, clock=time.monotonic):
        self._settings = settings
        self._store = store
        self._bus = bus
        self._worker = worker
        self._clock = clock
        self._started = False
        self._offset = 0
        self._inode: int | None = None
        self._line_no = 0
        self._pending: list[str] = []
        self._pending_start = 0
        self._lead: list[tuple[int, str]] = []
        self._tail: deque[tuple[int, str]] = deque(maxlen=TAIL_LINES)
        self._last_data_at: float | None = None
        self._burst: list[_Hit] = []
        self._burst_at: float | None = None
        self._mark: tuple[str, bool, float] | None = None

    def mark_trigger(self, scenario_id: str, *, replay: bool) -> None:
        """Remember who is about to write. The next incidents within 20 s inherit it."""
        self._mark = (scenario_id, replay, self._clock() + MARK_S)

    async def run_forever(self) -> None:
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("watcher poll failed")
            await asyncio.sleep(self._settings.watch_poll_s)

    async def poll_once(self) -> None:
        path = self._settings.watch_path
        if path is None:
            return
        chunk = await asyncio.to_thread(self._read_chunk, path, self._started, self._offset, self._inode)
        self._apply(chunk, self._clock())

    def _read_chunk(self, path: Path, started: bool, offset: int, inode: int | None) -> dict:
        """Bytes only up to the last newline. Decoding never raises (``errors="replace"``)."""
        try:
            handle = path.open("rb")
        except FileNotFoundError:
            return {"missing": True}
        with handle:
            try:
                stat = os.fstat(handle.fileno())
            except OSError:
                return {"missing": True}
            if not started:
                data = handle.read()
                lines = split_lines(data.decode("utf-8", errors="replace"))
                return {"prime": True, "lines": lines, "offset": len(data), "inode": stat.st_ino}
            reset = inode is not None and (stat.st_ino != inode or stat.st_size < offset)
            start = 0 if reset else offset
            handle.seek(start)
            data = handle.read()
            newline = data.rfind(b"\n")
            if newline < 0:
                return {"reset": reset, "lines": [], "offset": start, "inode": stat.st_ino}
            complete = data[: newline + 1]
            lines = split_lines(complete.decode("utf-8", errors="replace"))
            return {
                "reset": reset,
                "lines": lines,
                "offset": start + len(complete),
                "inode": stat.st_ino,
            }

    def _apply(self, chunk: dict, now: float) -> None:
        if chunk.get("missing"):
            self._pending = []
            self._pending_start = 0
            self._lead = []
            self._forget_position()
            self._started = True
            self._flush(now)
            return
        if chunk.get("prime"):
            self._remember_tail(chunk["lines"])
            self._offset = chunk["offset"]
            self._inode = chunk["inode"]
            self._started = True
            return
        if chunk.get("reset"):
            # The file was replaced or emptied. Emit what we already closed, then start over.
            self._flush(now, force=True)
            self._pending = []
            self._pending_start = 0
            self._lead = []
            self._tail.clear()
            self._line_no = 0
            self._last_data_at = None
        self._inode = chunk["inode"]
        self._offset = chunk["offset"]
        if chunk["lines"]:
            self._last_data_at = now
            self._take(chunk["lines"], now)
        elif (
            self._pending
            and self._last_data_at is not None
            and now - self._last_data_at >= self._settings.watch_silence_s
        ):
            self._close(now)
        self._flush(now)

    def _remember_tail(self, lines: list[str]) -> None:
        self._line_no = len(lines)
        tail = lines[-TAIL_LINES:]
        self._tail.clear()
        start = self._line_no - len(tail) + 1
        for number, line in enumerate(tail, start if tail else 1):
            self._tail.append((number, line))

    def _forget_position(self) -> None:
        self._offset = 0
        self._line_no = 0
        self._inode = None
        self._tail.clear()
        self._last_data_at = None

    def _snapshot_lead(self, start: int) -> list[tuple[int, str]]:
        first = max(1, start - LEAD_LINES)
        return [(number, text) for number, text in self._tail if first <= number < start]

    def _take(self, lines: list[str], now: float) -> None:
        for line in lines:
            if self._pending and is_entry_start(line):
                self._close(now)
            if not self._pending:
                self._pending_start = self._line_no + 1
                self._lead = self._snapshot_lead(self._pending_start)
            self._line_no += 1
            self._pending.append(line)
            self._tail.append((self._line_no, line))

    def _close(self, now: float) -> None:
        lines = self._pending
        start = self._pending_start
        lead = self._lead
        self._pending = []
        self._pending_start = 0
        self._lead = []
        if not lines:
            return
        events = parse_lines(
            lines,
            file=self._settings.watch_file,
            first_line_no=start,
            app_package=self._settings.app_package_hint,
        )
        for event in events:
            if event.level != "ERROR":
                continue
            body = [
                (start + index, text)
                for index, text in enumerate(lines[event.start_line - start : event.end_line - start + 1])
            ]
            room = EXCERPT_MAX_LINES - len(lead)
            chosen = [*lead, *body[:room]] if room > 0 else list(lead[:EXCERPT_MAX_LINES])
            if not self._burst:
                self._burst_at = now
            self._burst.append(_Hit(event, chosen))

    def _active_mark(self, now: float) -> tuple[str, bool] | None:
        if self._mark is None:
            return None
        scenario_id, replay, until = self._mark
        if now > until:
            return None
        return scenario_id, replay

    def _flush(self, now: float, *, force: bool = False) -> None:
        if not self._burst or self._burst_at is None:
            return
        if not force and now - self._burst_at < self._settings.watch_debounce_s:
            return
        hits = self._burst
        self._burst = []
        self._burst_at = None
        groups: dict[str, list[_Hit]] = {}
        order: list[str] = []
        for hit in hits:
            key = fingerprint(hit.event)
            if key not in groups:
                order.append(key)
                groups[key] = []
            groups[key].append(hit)
        moment = datetime.now(UTC)
        mark = self._active_mark(now)
        for key in order:
            self._emit(key, groups[key], moment, mark)

    def _emit(self, key: str, hits: list[_Hit], moment: datetime, mark: tuple[str, bool] | None) -> None:
        count = len(hits)
        existing = self._store.find_by_fingerprint(key)
        if (
            existing is not None
            and existing.origin in ("watch", "replay")
            and (moment - _aware(existing.last_seen)).total_seconds() < self._settings.watch_cooldown_s
        ):
            existing.occurrences += count
            existing.last_seen = moment
            self._store.update(existing)
            summary = IncidentSummary.from_incident(existing).model_dump(mode="json")
            self._bus.publish("incident.updated", summary)
            return
        chosen = hits[-1].lines
        origin = "watch"
        scenario_id = None
        if mark is not None:
            scenario_id, replay = mark
            origin = "replay" if replay else "watch"
        incident = Incident(
            id=new_incident_id(),
            title=redact(title_for(hits[-1].event)),
            origin=origin,
            scenario_id=scenario_id,
            fingerprint=key,
            status="queued",
            log_file=self._settings.watch_file,
            excerpt=redact("\n".join(text for _, text in chosen)),
            excerpt_start_line=chosen[0][0] if chosen else hits[-1].event.start_line,
            excerpt_end_line=chosen[-1][0] if chosen else hits[-1].event.end_line,
            first_seen=moment,
            last_seen=moment,
            occurrences=count,
        )
        self._store.add(incident)
        self._bus.publish("incident.created", IncidentSummary.from_incident(incident).model_dump(mode="json"))
        self._worker.enqueue(incident.id)
