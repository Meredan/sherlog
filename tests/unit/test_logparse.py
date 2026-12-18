"""Gate 3: log parser (data-model.md, PIVOT.md → Log-Parser, guides/phase-3.md).

Scenario logs are the recorded ``samples/logs/*.log`` once Phase 2 has written them.
Until ``pool-exhaustion.log`` exists, the same assertions run on ``tests/fixtures/logs/``.
"""

import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from sherlog.logparse import fingerprint, is_entry_start, parse_file, parse_lines, split_lines, title_for

pytestmark = [pytest.mark.p3]

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "samples" / "logs"
FIXTURES = ROOT / "tests" / "fixtures" / "logs"
APP = "dev.sherlog.shopflow"
_FLEET_SKIP = {"fleet/db.py", "fleet/admin.py"}


def scenario_log(name: str) -> Path:
    """Recorded sample if Phase 2 has written a non-empty file, otherwise the fixture."""
    sample = SAMPLES / f"{name}.log"
    if sample.is_file() and sample.stat().st_size > 0:
        return sample
    return FIXTURES / f"{name}.log"


def _parse(path: Path, app_package: str = "fleet"):
    return parse_file(path, file=path.name, app_package=app_package)


def _lines(path: Path) -> list[str]:
    return split_lines(path.read_text(encoding="utf-8"))


def _errors(events):
    return [event for event in events if event.level == "ERROR"]


def _only_error(events):
    errors = _errors(events)
    assert len(errors) == 1, [event.message for event in errors]
    return errors[0]


def _one(text: str, app_package: str = "fleet"):
    events = parse_lines(split_lines(text), file="x.log", app_package=app_package)
    assert len(events) == 1, events
    return events[0]


def _expected_app_frame(stack: list[str]) -> str | None:
    """The rule from PIVOT.md, computed independently of the parser."""
    for line in stack:
        match = re.search(r'File "([^"]+)", line \d+, in (\S+)', line)
        if not match:
            continue
        path, func = match.group(1), match.group(2)
        index = path.find("/fleet/")
        if index >= 0:
            relative = path[index + 1 :]
        elif path.startswith("fleet/"):
            relative = path
        else:
            continue
        if relative in _FLEET_SKIP:
            continue
        return f"{relative}:{func}"
    return None


def _recorded_logs() -> list[Path]:
    found = sorted(path for path in SAMPLES.glob("*.log") if path.stat().st_size > 0)
    return found or [FIXTURES / "plain-format.log"]


# --- line breaks and entry starts -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a\nb", ["a", "b"]),
        ("a\r\nb\rc", ["a", "b", "c"]),
        ("a\n", ["a"]),
        ("a\n\n", ["a", ""]),
        ("", []),
        ("a\u2028b", ["a\u2028b"]),
        ("a\x0cb", ["a\x0cb"]),
        ("a\u2028b\nc", ["a\u2028b", "c"]),
    ],
)
def test_split_lines_keeps_unicode_and_form_feed_inside_the_line(text, expected):
    assert split_lines(text) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("2026-12-18 13:39:54,301 ERROR [support-agent] Ticket T-1002 failed", True),
        ("2026-11-15T10:00:00.000+01:00 ERROR 1 --- [x] [main] t.Test : FAKE:LOOP", True),
        ("2026-12-18 14:02:11,000 INFO Job started", True),
        ('  File "/app/fleet/tools/crm.py", line 2, in shipping_city', False),
        ("Traceback (most recent call last):", False),
        ("Stack (most recent call last):", False),
        ("TypeError: 'NoneType' object is not subscriptable", False),
        ("Caused by: java.io.IOException: nope", False),
        ("The above exception was the direct cause of the following exception:", False),
        ("During handling of the above exception, another exception occurred:", False),
        ("\t... 42 more", False),
        ("           ^^^^^^^^^^^^^^^^^^^^^^^", False),
        ("", False),
    ],
)
def test_is_entry_start(line, expected):
    assert is_entry_start(line) is expected


def test_empty_file_and_empty_input():
    assert parse_lines([], file="empty.log") == []
    assert _parse(FIXTURES / "empty.log") == []


def test_a_line_without_a_timestamp_at_the_start_stays_attached():
    events = _parse(FIXTURES / "orphan-first-line.log")
    dated = [event for event in events if event.timestamp is not None]
    assert [(event.level, event.message) for event in dated] == [("INFO", "started"), ("ERROR", "boom")]
    assert any(event.timestamp is None for event in events)


def test_first_line_no_shifts_numbers():
    lines = ["2026-12-18 10:00:00 ERROR boom", "    more", "2026-12-18 10:00:01 INFO ok"]
    events = parse_lines(lines, file="x.log", first_line_no=101)
    assert [(event.start_line, event.end_line) for event in events] == [(101, 102), (103, 103)]


def test_an_impossible_timestamp_is_none_and_the_level_remains():
    event = _one("2026-13-45 99:99:99 ERROR impossible date")
    assert event.timestamp is None
    assert event.level == "ERROR"
    assert event.message == "impossible date"


# --- recorded samples ------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", _recorded_logs(), ids=lambda path: path.name)
def test_recorded_sample_events_follow_the_timestamp_lines(path):
    lines = _lines(path)
    events = _parse(path)
    starts = [number for number, line in enumerate(lines, 1) if is_entry_start(line)]
    assert [event.start_line for event in events] == starts
    assert events
    assert events[-1].end_line == len(lines)
    for current, following in zip(events, events[1:], strict=False):
        assert current.end_line == following.start_line - 1
    for event in events:
        if event.level == "ERROR" and any(line.startswith("Traceback") for line in event.stack):
            assert event.exception_class
            assert event.app_frame == _expected_app_frame(event.stack)


def test_missing_address_sample():
    error = _only_error(_parse(scenario_log("missing-address")))
    assert error.level == "ERROR"
    assert error.logger == "support-agent"
    assert error.message.startswith("Ticket ")
    assert error.message.endswith("failed")
    stack = "\n".join(error.stack)
    assert "Traceback (most recent call last):" in stack
    assert "TypeError: 'NoneType' object is not subscriptable" in stack
    assert "crm.py" in stack and "shipping_city" in stack
    assert error.exception_class == "TypeError"
    assert error.app_frame == _expected_app_frame(error.stack)
    assert error.app_frame is not None
    assert error.app_frame.startswith("fleet/")
    assert not error.app_frame.startswith("fleet/db.py")
    assert "^^^^" in stack  # caret lines from the real traceback stay on this event


def test_bad_config_sample():
    error = _only_error(_parse(scenario_log("bad-config")))
    assert error.logger == "research-agent"
    assert "Research task failed" in error.message
    stack = "\n".join(error.stack)
    assert "ValueError: could not convert string to float: '0,7'" in stack
    assert error.exception_class == "ValueError"
    assert error.app_frame == _expected_app_frame(error.stack)
    assert error.app_frame is not None and error.app_frame.startswith("fleet/")


def test_pool_exhaustion_sample():
    events = _parse(scenario_log("pool-exhaustion"))
    leaks = [event for event in events if "Connection leak detection triggered" in event.message]
    assert len(leaks) >= 3
    error = next(event for event in _errors(events) if "Inventory lookup failed" in event.message)
    assert leaks[0].start_line < error.start_line
    for leak in leaks:
        assert leak.level == "WARN"
        assert leak.logger == "fleet.db"
        body = "\n".join(leak.stack)
        assert "Stack (most recent call last):" in body
        assert "scraper.py" in body and "save_results" in body
        assert leak.app_frame == _expected_app_frame(leak.stack)
        if leak.app_frame is not None:
            assert not leak.app_frame.startswith(("fleet/db.py", "fleet/admin.py"))
    stack = "\n".join(error.stack)
    assert error.logger == "support-agent"
    assert error.exception_class == "fleet.db.PoolTimeoutError"
    assert "connection pool exhausted" in stack
    assert "inventory.py" in stack
    assert error.app_frame == _expected_app_frame(error.stack)
    assert error.app_frame is not None
    assert not error.app_frame.startswith(("fleet/db.py", "fleet/admin.py"))


def test_healthy_sample_has_no_error():
    path = scenario_log("healthy")
    events = _parse(path)
    assert events
    assert not _errors(events)
    assert all(event.level == "INFO" for event in events)
    assert all(event.exception_class is None for event in events)


def test_python_generic_sample_has_no_fleet_frame():
    error = _only_error(_parse(scenario_log("python-generic")))
    assert error.logger == "billing"
    assert error.message == "Invoice export failed"
    assert error.exception_class == "FileNotFoundError"
    assert "No such file or directory" in "\n".join(error.stack)
    assert error.app_frame is None


def test_level_and_timestamp_of_a_python_logging_line():
    event = _parse(scenario_log("missing-address"))[0]
    line = _lines(scenario_log("missing-address"))[0]
    stamp = line.split(" ERROR ")[0].strip()
    assert event.timestamp == datetime.fromisoformat(stamp.replace(",", ".", 1))
    assert event.level == "ERROR"


# --- generic format, Spring, chains ----------------------------------------------------------------------


def test_plain_format_is_time_level_message():
    events = _parse(FIXTURES / "plain-format.log")
    assert [event.level for event in events] == ["INFO", "WARN", "ERROR", "DEBUG"]
    assert [event.message for event in events] == [
        "Job started",
        "Disk almost full",
        "Export failed for batch 17",
        "cleanup done",
    ]
    assert all(event.logger is None for event in events)
    assert events[1].timestamp is not None
    assert events[1].timestamp.microsecond == 123000


def test_spring_format_keeps_every_bracket_block_and_a_logger_with_brackets():
    line = (
        "2026-11-15T10:00:00.000+01:00 ERROR 1 --- [shopflow] [http-nio-8081-exec-3] "
        "o.a.c.c.C.[.[.[/].[dispatcherServlet] : Servlet.service() failed"
    )
    event = _one(line)
    assert event.level == "ERROR"
    assert event.logger == "o.a.c.c.C.[.[.[/].[dispatcherServlet]"
    assert event.message == "Servlet.service() failed"
    assert event.timestamp == datetime.fromisoformat("2026-11-15T10:00:00.000+01:00")


def test_spring_fake_marker_line():
    event = _one("2026-11-15T10:00:00.000+01:00 ERROR 1 --- [x] [main] t.Test : FAKE:LOOP")
    assert event.logger == "t.Test"
    assert event.message == "FAKE:LOOP"
    assert event.level == "ERROR"


def test_caused_by_uses_the_innermost_class_and_prefers_the_app_package():
    events = _parse(FIXTURES / "caused-by-chain.log", app_package=APP)
    assert len(events) == 1
    error = events[0]
    assert error.exception_class == "java.net.ConnectException"
    assert "dev.sherlog.shopflow.order.OrderService.placeOrder" in (error.app_frame or "")
    bare = _parse(FIXTURES / "caused-by-chain.log", app_package="")
    assert "com.acme.shop.Checkout.pay" in (bare[0].app_frame or "")
    assert "java.net.Socket.connect" not in (bare[0].app_frame or "")


def test_exception_class_can_come_from_the_message_alone():
    error = _only_error(_parse(FIXTURES / "message-only-exception.log"))
    assert error.logger == "o.a.c.c.C.[.[.[/].[dispatcherServlet]"
    assert error.exception_class == "java.lang.IllegalArgumentException"
    assert error.app_frame is None


def test_python_chain_uses_the_first_blocks_exception_and_skips_db_py():
    error = _only_error(_parse(FIXTURES / "python-chain.log"))
    assert error.exception_class == "ValueError"
    assert "RuntimeError" not in (error.exception_class or "")
    assert error.app_frame == "fleet/agents/research.py:run"
    assert "db.py" not in (error.app_frame or "")


def test_during_handling_also_keeps_the_first_exception():
    text = """\
2026-12-18 14:02:11,000 ERROR [support-agent] boom
Traceback (most recent call last):
  File "/app/fleet/tools/crm.py", line 2, in shipping_city
    return customer["address"]["city"]
TypeError: 'NoneType' object is not subscriptable

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "/app/fleet/db.py", line 9, in wrapper
    raise RuntimeError("cleanup")
RuntimeError: cleanup
"""
    error = _one(text)
    assert error.exception_class == "TypeError"
    assert error.app_frame == "fleet/tools/crm.py:shipping_city"


# --- fingerprint and title -------------------------------------------------------------------------------


def _spring_error(*, ts="2026-11-15T10:00:00.000+01:00", pid=1, thread="exec-1", line_no=38):
    return (
        f"{ts} ERROR {pid} --- [shopflow] [{thread}] d.s.s.order.OrderService : request failed\n"
        "java.lang.NullPointerException: something broke\n"
        f"\tat dev.sherlog.shopflow.order.OrderService.shippingCity(OrderService.java:{line_no})\n"
        "\tat java.base/java.lang.Thread.run(Thread.java:1583)"
    )


def test_fingerprint_is_sha1_and_ignores_time_thread_and_line_number():
    base = fingerprint(_one(_spring_error(), app_package=APP))
    assert re.fullmatch(r"[0-9a-f]{40}", base)
    other = fingerprint(
        _one(
            _spring_error(ts="2026-11-16T23:59:59.999+01:00", pid=99, thread="exec-9", line_no=57),
            app_package=APP,
        )
    )
    assert other == base


def test_a_different_class_or_frame_changes_the_fingerprint():
    base = fingerprint(_one(_spring_error(), app_package=APP))
    other_class = _spring_error().replace("NullPointerException", "IllegalStateException")
    other_frame = _spring_error().replace("shippingCity", "placeOrder")
    assert fingerprint(_one(other_class, app_package=APP)) != base
    assert fingerprint(_one(other_frame, app_package=APP)) != base


def test_python_fingerprint_ignores_ticket_and_conn_number():
    def event(ticket: str, conn: str, stamp: str):
        text = (
            f"{stamp} ERROR [support-agent] Ticket {ticket} failed\n"
            "Traceback (most recent call last):\n"
            '  File "/app/fleet/tools/crm.py", line 2, in shipping_city\n'
            f"    return customer['address']  # {conn}\n"
            "TypeError: 'NoneType' object is not subscriptable\n"
        )
        return _one(text)

    first = event("T-1002", "conn-1", "2026-12-18 13:39:54,301")
    second = event("T-9999", "conn-8", "2026-12-18 18:01:02,007")
    assert first.app_frame == second.app_frame
    assert fingerprint(first) == fingerprint(second)
    other_logger = _one(
        "2026-12-18 13:39:54,301 ERROR [research-agent] Ticket T-1002 failed\n"
        "Traceback (most recent call last):\n"
        '  File "/app/fleet/tools/crm.py", line 2, in shipping_city\n'
        "    return x\n"
        "TypeError: 'NoneType' object is not subscriptable\n"
    )
    assert fingerprint(other_logger) != fingerprint(first)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Order 4711 failed after 3 retries", "Order 9 failed after 12 retries"),
        ("request deadbeefcafe failed", "request 0a1b2c3d4e5f6a7b failed"),
        (
            "job 123e4567-e89b-12d3-a456-426614174000 aborted",
            "job a987fbc9-4bed-3078-cf07-9141ba07c9f3 aborted",
        ),
        ("Connection leak for conn-1", "Connection leak for conn-12"),
    ],
)
def test_message_fingerprint_ignores_numbers_hex_uuids_and_conn(first, second):
    left = _one(f"2026-12-18 10:00:00 ERROR {first}")
    right = _one(f"2026-12-18 11:22:33 ERROR {second}")
    assert left.exception_class is None
    assert fingerprint(left) == fingerprint(right)


def test_message_fingerprint_differs_for_a_different_error():
    left = _one("2026-12-18 10:00:00 ERROR Export failed")
    right = _one("2026-12-18 10:00:00 ERROR Import failed")
    assert fingerprint(left) != fingerprint(right)


def test_scenario_errors_have_different_fingerprints():
    names = ["missing-address", "bad-config", "pool-exhaustion", "python-generic"]
    prints = []
    for name in names:
        events = _parse(scenario_log(name))
        error = (
            _only_error(events)
            if name != "pool-exhaustion"
            else next(event for event in events if event.exception_class == "fleet.db.PoolTimeoutError")
        )
        prints.append(fingerprint(error))
    assert len(set(prints)) == len(names)


def test_titles_use_the_short_class_name_and_stay_within_80():
    missing = title_for(_only_error(_parse(scenario_log("missing-address"))))
    assert missing == "TypeError: 'NoneType' object is not subscriptable"
    assert len(missing) <= 80
    config = title_for(_only_error(_parse(scenario_log("bad-config"))))
    assert config.startswith("ValueError: could not convert string to float")
    assert len(config) <= 80
    generic = title_for(_only_error(_parse(scenario_log("python-generic"))))
    assert generic.startswith("FileNotFoundError:")
    assert len(generic) <= 80
    assert "\n" not in generic


def test_title_without_an_exception_uses_the_message_and_redacts_before_cutting():
    long_message = "Payment provider did not answer " + "in time " * 30
    title = title_for(_one(f"2026-12-18 10:00:00 ERROR {long_message}"))
    assert title.startswith("Payment provider did not answer")
    assert len(title) <= 80
    secret = title_for(_one("2026-12-18 10:00:00 ERROR boom\nRuntimeError: password=hunter2\n"))
    assert "hunter2" not in secret
    assert "password=[REDACTED]" in secret


def test_a_line_longer_than_2000_characters_still_parses():
    line = "2026-12-18 10:00:00 ERROR " + ("x" * 5000)
    event = _one(line)
    assert event.level == "ERROR"
    assert len(event.message) <= 2000


def test_a_hostile_frame_line_parses_in_under_two_seconds():
    """Subprocess with a hard timeout: a backtracking frame regex must fail the test, not hang."""
    code = """
import time
from sherlog.logparse import parse_lines
line = "    at " + ("a/" * 100_000) + "x"
started = time.perf_counter()
parse_lines([line], file="evil.log")
elapsed = time.perf_counter() - started
raise SystemExit(0 if elapsed < 2 else 2)
"""
    try:
        done = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env={**__import__("os").environ, "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AssertionError("hostile frame line did not finish within 2s") from exc
    assert done.returncode == 0, done.stderr
