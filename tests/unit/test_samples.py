"""Gate 2: sample logs contain the stable substrings from contracts/fleet.md."""

import re
from pathlib import Path

import pytest

pytestmark = [pytest.mark.p2]

ROOT = Path(__file__).resolve().parents[2]
LOGS = ROOT / "samples" / "logs"

EVENT_START = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")
LEVEL = re.compile(r"\s(TRACE|DEBUG|INFO|WARN|ERROR|FATAL)\s")

LEAK_WARNING = (
    "WARN",
    (
        "Connection leak detection triggered",
        "Stack (most recent call last):",
        "save_results",
        "scraper.py",
        "[fleet.db]",
    ),
)
POOL_TIMEOUT = (
    "ERROR",
    (
        "Inventory lookup failed",
        "fleet.db.PoolTimeoutError: connection pool exhausted (3/3 in use, waited 2.0s)",
        "[support-agent]",
        "inventory.py",
    ),
)
REQUIRED = [
    (
        "missing-address",
        (
            "ERROR",
            (
                "TypeError: 'NoneType' object is not subscriptable",
                "shipping_city",
                "crm.py",
                "[support-agent]",
                "failed",
            ),
        ),
    ),
    (
        "bad-config",
        (
            "ERROR",
            (
                "ValueError: could not convert string to float: '0,7'",
                "Research task failed",
                "research.py",
                "[research-agent]",
            ),
        ),
    ),
    ("pool-exhaustion", LEAK_WARNING),
    ("pool-exhaustion", POOL_TIMEOUT),
]


def _read(name: str) -> str:
    path = LOGS / name
    assert path.is_file(), f"missing: {path}"
    return path.read_text(encoding="utf-8")


def _events(text: str) -> list[tuple[str | None, str]]:
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if EVENT_START.match(line) or not blocks:
            blocks.append([line])
        else:
            blocks[-1].append(line)
    result = []
    for block in blocks:
        match = LEVEL.search(block[0]) if EVENT_START.match(block[0]) else None
        result.append((match.group(1) if match else None, "\n".join(block)))
    return result


def _matching(events, spec) -> list[int]:
    level, parts = spec
    return [i for i, (lvl, body) in enumerate(events) if lvl == level and all(part in body for part in parts)]


@pytest.mark.parametrize(
    ("scenario_id", "spec"),
    REQUIRED,
    ids=[f"{scenario_id}-{spec[0]}" for scenario_id, spec in REQUIRED],
)
def test_sample_log_contains_the_stable_substrings(scenario_id, spec):
    events = _events(_read(f"{scenario_id}.log"))
    assert _matching(events, spec), f"no {spec[0]} event containing {spec[1]!r}"


def test_pool_exhaustion_leak_warning_comes_before_the_timeout_error():
    events = _events(_read("pool-exhaustion.log"))
    warnings = _matching(events, LEAK_WARNING)
    errors = _matching(events, POOL_TIMEOUT)
    assert warnings and errors
    assert warnings[0] < errors[0]
    assert len(warnings) == 3


def test_pool_exhaustion_has_exactly_one_error_event():
    events = _events(_read("pool-exhaustion.log"))
    assert sum(1 for level, _ in events if level == "ERROR") == 1


def test_healthy_log_has_no_error():
    text = _read("healthy.log")
    events = _events(text)
    assert any(level == "INFO" for level, _ in events)
    assert "ERROR" not in text
    assert 'step=2 tool=web_search args="pool sizing" tokens_in=812 tokens_out=96' in text
    assert "step=1 tool=fetch_page url=https://example.com/p/3 status=200" in text
    assert "ticket=T-1042 step=3 tool=lookup_inventory sku=A-100 stock=12" in text


def test_python_generic_log_is_a_foreign_stacktrace():
    text = _read("python-generic.log")
    assert any(EVENT_START.match(line) for line in text.splitlines())
    assert "Traceback (most recent call last):" in text
    assert re.search(r'^\s+File ".+", line \d+, in \w+', text, re.MULTILINE)
    assert "/fleet/" not in text
    assert "support-agent" not in text
    assert "research-agent" not in text
    assert "scraper-agent" not in text


def test_no_sample_log_contains_a_home_directory():
    files = sorted(path for path in LOGS.rglob("*") if path.is_file())
    assert files, f"no sample logs under {LOGS}"
    offenders = [
        path.name
        for path in files
        if any(
            token in path.read_text(encoding="utf-8", errors="replace")
            for token in ("/home/", "/Users/", "/tmp/")
        )
    ]
    assert offenders == []
