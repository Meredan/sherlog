"""Gate 6: replay shifts timestamps onto now and keeps everything else."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sherlog.logparse import split_lines
from sherlog.scenarios import replay_lines
from tests.conftest import REPO

pytestmark = [pytest.mark.p6]

_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?")


def _moments(lines: list[str]) -> list[datetime]:
    found = []
    for line in lines:
        match = _STAMP.match(line)
        if match is None:
            continue
        found.append(datetime.fromisoformat(match.group(0).replace(",", ".", 1)))
    return found


def _gaps(moments: list[datetime]) -> list[float]:
    return [(later - earlier).total_seconds() for earlier, later in zip(moments, moments[1:])]


def test_sample_timestamps_move_to_now_and_keep_their_gaps():
    sample = REPO / "samples" / "logs" / "missing-address.log"
    original = split_lines(sample.read_text(encoding="utf-8"))
    now = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
    replayed = replay_lines(sample, now)

    assert len(replayed) == len(original)
    for before, after in zip(original, replayed, strict=True):
        if _STAMP.match(before) is None:
            assert after == before
        else:
            assert after[len(_STAMP.match(before).group(0)) :] == before[len(_STAMP.match(before).group(0)) :]

    old = _moments(original)
    new = _moments(replayed)
    assert new[0].replace(tzinfo=UTC) == now
    assert _gaps(new) == pytest.approx(_gaps(old))
    assert replayed[0].startswith("2030-01-02 03:04:05,000")
    assert ",276" not in replayed[0]


def test_spelling_of_the_timestamp_is_preserved(tmp_path):
    sample = tmp_path / "mixed.log"
    sample.write_text(
        "2026-06-01T00:00:00.500Z ERROR [scraper-agent] first\n"
        "traceback line stays\n"
        "2026-06-01T02:00:00.500+02:00 INFO  [scraper-agent] second\n"
        "2026-06-01 00:00:03,250 WARN  [fleet.db] third\n",
        encoding="utf-8",
    )
    now = datetime(2031, 5, 6, 7, 8, 9, 250000, tzinfo=UTC)
    replayed = replay_lines(sample, now)

    # The +02:00 line is the same instant as the first one, shown in that zone.
    assert replayed[0] == "2031-05-06T07:08:09.250Z ERROR [scraper-agent] first"
    assert replayed[1] == "traceback line stays"
    assert replayed[2] == "2031-05-06T09:08:09.250+02:00 INFO  [scraper-agent] second"
    assert replayed[3] == "2031-05-06 07:08:12,000 WARN  [fleet.db] third"


def test_a_log_without_timestamps_is_unchanged(tmp_path):
    sample = Path(tmp_path) / "plain.log"
    sample.write_text("hello\nworld\n", encoding="utf-8")
    assert replay_lines(sample, datetime.now(UTC)) == ["hello", "world"]


def test_gaps_survive_a_day_boundary(tmp_path):
    sample = tmp_path / "day.log"
    sample.write_text(
        "2026-01-01 23:59:59,000 INFO  [support-agent] late\n"
        "2026-01-02 00:00:01,500 INFO  [support-agent] early\n",
        encoding="utf-8",
    )
    now = datetime(2030, 3, 4, 5, 6, 7, tzinfo=UTC)
    replayed = replay_lines(sample, now)
    moments = _moments(replayed)
    assert moments[1] - moments[0] == timedelta(seconds=2.5)
