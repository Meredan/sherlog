"""Gate 2: samples/scenarios.json loads into Scenario (data-model.md)."""

import json
from pathlib import Path

import pytest

from sherlog.models import Scenario

pytestmark = [pytest.mark.p2]

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_FILE = ROOT / "samples" / "scenarios.json"
IDS = ["missing-address", "bad-config", "pool-exhaustion"]

EXPECTED = {
    "missing-address": {
        "title": "Missing address",
        "button_label": "Missing address",
        "requests": [{"method": "POST", "path": "/tickets", "body": {"customer_id": 3}}],
        "sample_log": "samples/logs/missing-address.log",
        "expected": {
            "root_cause_file": "tools/crm.py",
            "category": "code",
            "must_mention": ["address"],
            "must_not_blame": None,
        },
    },
    "bad-config": {
        "title": "Bad config",
        "button_label": "Bad config",
        "requests": [
            {"method": "POST", "path": "/research", "body": {"topic": "pool sizing", "mode": "deep"}}
        ],
        "sample_log": "samples/logs/bad-config.log",
        "expected": {
            "root_cause_file": "config/agents.toml",
            "category": "config",
            "must_mention": ["temperature"],
            "must_not_blame": None,
        },
    },
    "pool-exhaustion": {
        "title": "Pool exhaustion",
        "button_label": "Exhaust DB pool",
        "requests": [
            {"method": "POST", "path": "/scrape", "body": {"pages": 3}, "repeat": 3},
            {"sleep_ms": 3000},
            {"method": "GET", "path": "/inventory/A-100"},
        ],
        "sample_log": "samples/logs/pool-exhaustion.log",
        "expected": {
            "root_cause_file": "agents/scraper.py",
            "category": "code",
            "must_mention": ["leak", "connection"],
            "must_not_blame": "inventory.py",
        },
    },
}


def _raw() -> list[dict]:
    return json.loads(SCENARIOS_FILE.read_text(encoding="utf-8"))


def _scenarios() -> dict[str, Scenario]:
    return {item.id: item for item in (Scenario.model_validate(row) for row in _raw())}


def _normalize_step(step: dict) -> dict:
    if step.get("sleep_ms") is not None:
        return {"sleep_ms": step["sleep_ms"]}
    return {
        "method": step["method"],
        "path": step["path"],
        "body": step.get("body"),
        "repeat": step.get("repeat") or 1,
    }


def test_file_is_a_list_with_exactly_three_ids_in_order():
    raw = _raw()
    assert isinstance(raw, list)
    assert [item["id"] for item in raw] == IDS


def test_every_entry_loads_into_the_scenario_model():
    for item in _raw():
        assert Scenario.model_validate(item).id == item["id"]


def test_no_unknown_keys_in_the_file():
    for item in _raw():
        assert set(item) == {"id", "title", "button_label", "requests", "sample_log", "expected"}
        assert set(item["expected"]) <= {"root_cause_file", "category", "must_mention", "must_not_blame"}
        for step in item["requests"]:
            assert set(step) <= {"method", "path", "body", "repeat", "sleep_ms"}, step


@pytest.mark.parametrize("scenario_id", IDS)
def test_fields_match_the_data_model(scenario_id):
    scenario = _scenarios()[scenario_id]
    want = EXPECTED[scenario_id]
    assert scenario.title == want["title"]
    assert scenario.button_label == want["button_label"]
    assert str(scenario.sample_log) == want["sample_log"]
    assert str(scenario.expected.root_cause_file) == want["expected"]["root_cause_file"]
    assert scenario.expected.category == want["expected"]["category"]
    assert scenario.expected.must_mention == want["expected"]["must_mention"]
    assert scenario.expected.must_not_blame == want["expected"]["must_not_blame"]
    got_steps = [_normalize_step(step.model_dump()) for step in scenario.requests]
    assert got_steps == [_normalize_step(step) for step in want["requests"]]


@pytest.mark.parametrize("scenario_id", IDS)
def test_sample_log_exists_and_is_not_empty(scenario_id):
    path = ROOT / _scenarios()[scenario_id].sample_log
    assert path.is_file(), f"missing: {path}"
    assert path.stat().st_size > 0


@pytest.mark.parametrize("scenario_id", IDS)
def test_root_cause_file_exists_under_fleet(scenario_id):
    path = ROOT / "fleet" / _scenarios()[scenario_id].expected.root_cause_file
    assert path.is_file(), f"missing: {path}"
