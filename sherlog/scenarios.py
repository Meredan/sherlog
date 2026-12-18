"""Load ``samples/scenarios.json`` and shift a sample log onto "now" for replay."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from sherlog.logparse import split_lines
from sherlog.models import Scenario

# Same shape as a log entry start, plus the fraction and zone we have to keep.
_STAMP = re.compile(
    r"^(?P<stamp>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?P<frac>[.,]\d+)?"
    r"(?P<zone>Z|[+-]\d{2}(?::?\d{2})?)?)"
)


def load_scenarios(samples_dir: Path) -> list[Scenario]:
    """Read the scenario file. A missing file means there are no scenarios."""
    path = Path(samples_dir) / "scenarios.json"
    if not path.is_file():
        return []
    return [Scenario.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))]


def _parse_stamp(stamp: str) -> datetime | None:
    try:
        return datetime.fromisoformat(stamp.replace(",", ".", 1))
    except ValueError:
        return None


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _format_stamp(match: re.Match[str], moment: datetime) -> str:
    """Rebuild one timestamp in the exact spelling of the sample (separator, fraction, zone)."""
    stamp = match["stamp"]
    text = f"{moment:%Y-%m-%d}{stamp[10]}{moment:%H:%M:%S}"
    frac = match["frac"]
    if frac:
        text += frac[0] + f"{moment.microsecond:06d}"[: len(frac) - 1]
    return text + (match["zone"] or "")


def replay_lines(sample_log: Path, now: datetime) -> list[str]:
    """Sample lines with leading timestamps shifted so the first one lands on ``now``.

    The gap between two stamped lines stays the same. A line without a timestamp is copied.
    A naive timestamp is treated as UTC. The original spelling (``T`` or space, comma or dot,
    fraction width, zone suffix) is kept.
    """
    lines = split_lines(Path(sample_log).read_text(encoding="utf-8", errors="replace"))
    found: list[tuple[int, re.Match[str], datetime]] = []
    for index, line in enumerate(lines):
        match = _STAMP.match(line)
        if match is None:
            continue
        parsed = _parse_stamp(match["stamp"])
        if parsed is not None:
            found.append((index, match, parsed))
    if not found:
        return lines
    delta = _utc(now) - _utc(found[0][2])
    shifted = list(lines)
    for index, match, parsed in found:
        moved = _utc(parsed) + delta
        # A zoned sample keeps that zone's wall clock. A naive sample is printed as UTC.
        display = moved.astimezone(parsed.tzinfo) if parsed.tzinfo is not None else moved.replace(tzinfo=None)
        shifted[index] = _format_stamp(match, display) + lines[index][match.end() :]
    return shifted
