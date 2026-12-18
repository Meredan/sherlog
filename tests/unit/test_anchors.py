"""Gate 2: anchor lines, and no hint words in the fleet package."""

import re
from pathlib import Path

import pytest

pytestmark = [pytest.mark.p2]

ROOT = Path(__file__).resolve().parents[2]
FLEET = ROOT / "fleet"

ANCHORS = [
    (FLEET / "tools" / "crm.py", 'return customer["address"]["city"]'),
    (FLEET / "agents" / "research.py", 'temperature = float(settings["temperature"])'),
    (FLEET / "agents" / "scraper.py", "conn = pool.acquire()"),
    (FLEET / "config" / "agents.toml", 'temperature = "0,7"'),
]


@pytest.mark.parametrize(("path", "anchor"), ANCHORS, ids=[path.name for path, _ in ANCHORS])
def test_anchor_line_appears_exactly_once(path, anchor):
    assert path.is_file(), f"missing: {path}"
    text = path.read_text(encoding="utf-8")
    assert [line.strip() for line in text.splitlines()].count(anchor) == 1
    assert text.count(anchor) == 1


def test_fleet_sources_do_not_hint_at_the_faults():
    """Skip db.py, admin.py, and fleet/tests.

    The contract names the pytest modules with ``bug`` in the filename and the
    pool message, which contains ``leak``, has to be asserted from those tests.
    db.py owns that message. admin.py is the other allowed module.
    """
    allowed_names = {"db.py", "admin.py"}
    sources = [
        path
        for path in sorted(FLEET.rglob("*.py"))
        if "tests" not in path.parts and path.name not in allowed_names
    ]
    assert sources, f"no Python files under {FLEET}"
    forbidden = re.compile(r"bug|leak", re.IGNORECASE)
    hits = []
    for path in sources:
        relative = path.relative_to(FLEET)
        if forbidden.search(str(relative)):
            hits.append(f"{relative} (filename)")
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if forbidden.search(line):
                hits.append(f"{relative}:{number}: {line.strip()}")
    assert hits == []


def test_leak_phrase_is_in_db_module():
    text = (FLEET / "db.py").read_text(encoding="utf-8")
    assert "Connection leak detection triggered for conn-" in text
    assert "Stack (most recent call last):" in text
    assert "traceback.format_stack(limit=8)" in text
