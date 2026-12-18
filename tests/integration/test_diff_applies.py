"""Gate 4: each scenario diff applies to a copy of fleet/ (SC-005)."""

import shutil
from pathlib import Path

import pytest

from tests.unit.test_report import apply_diff, build, script_payload, tree_hashes

pytestmark = [pytest.mark.p4]

REPO = Path(__file__).resolve().parents[2]
FLEET = REPO / "fleet"
SAMPLES = REPO / "samples" / "logs"
CASES = (
    ("missing-address", "tools/crm.py", 'city = address.get("city")'),
    ("bad-config", "config/agents.toml", 'temperature = "0.7"'),
    ("pool-exhaustion", "agents/scraper.py", "with pool.connection() as conn:"),
)


@pytest.mark.parametrize(("scenario_id", "path", "replacement"), CASES)
def test_scenario_diff_applies(settings_tmp, tmp_path, scenario_id, path, replacement):
    shutil.copyfile(SAMPLES / f"{scenario_id}.log", settings_tmp.log_dir / f"{scenario_id}.log")
    before = tree_hashes(FLEET)
    report = build(settings_tmp, script_payload(scenario_id, f"{scenario_id}.log"))
    assert tree_hashes(FLEET) == before

    assert report.fix and report.fix.diff
    assert report.fix.diff.startswith("--- a/")
    assert f"+++ b/{path}" in report.fix.diff

    copy = tmp_path / "fleet"
    shutil.copytree(FLEET, copy, ignore=shutil.ignore_patterns("__pycache__", ".git"))
    original = tree_hashes(copy)
    apply_diff(report.fix.diff, copy)
    changed = sorted(
        name
        for name in set(original) | set(tree_hashes(copy))
        if original.get(name) != tree_hashes(copy).get(name)
    )
    assert changed == [path]
    assert replacement in (copy / path).read_text(encoding="utf-8")
    assert tree_hashes(FLEET) == before
