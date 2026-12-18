"""Gate 1: models from data-model.md."""

import re
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from sherlog.models import Incident, IncidentSummary, Report, ReportIn, Step, new_incident_id

pytestmark = [pytest.mark.p1]

NOW = datetime(2026, 11, 15, 10, 0, 0, 123000, tzinfo=UTC)


def step_data(**changes) -> dict:
    data = {
        "index": 1,
        "tool": "search_logs",
        "args_summary": 'pattern="TypeError" file=fleet.log',
        "result_summary": "7 matches",
        "result_preview": "   120| ERROR TypeError – ü",
        "status": "ok",
        "duration_ms": 12,
    }
    return data | changes


def report_data() -> dict:
    return {
        "summary": "The support agent reads a missing address.",
        "no_failure_found": False,
        "symptom": "Ticket creation fails for customer 3.",
        "root_cause": {
            "description": "shipping_city indexes a missing address.",
            "category": "code",
            "file": "tools/crm.py",
            "line": 42,
        },
        "evidence": [
            {
                "kind": "log",
                "file": "fleet.log",
                "start_line": 10,
                "end_line": 12,
                "quote": "    10| ERROR TypeError",
                "why": "shows the crash",
            }
        ],
        "fix": {
            "explanation": "Stop when the address is missing.",
            "edits": [
                {
                    "path": "tools/crm.py",
                    "start_line": 3,
                    "end_line": 3,
                    "original": '    return customer["address"]["city"]',
                    "replacement": '    address = customer.get("address") or {}\n    return address.get("city")',
                }
            ],
            "diff": "--- a/tools/crm.py\n+++ b/tools/crm.py\n",
            "notes": ["edit 2 dropped: original text did not match"],
        },
        "confidence": "high",
        "confidence_reason": "Log and source agree.",
        "open_questions": ["Are there other callers?"],
        "incomplete": True,
        "model": "fake-sherlog",
        "duration_ms": 1234,
        "created_at": NOW,
    }


def incident_data(**changes) -> dict:
    data = {
        "id": "inc_0123abcd",
        "title": "TypeError: 'NoneType' object is not subscriptable",
        "origin": "watch",
        "scenario_id": "missing-address",
        "fingerprint": "a" * 40,
        "status": "done",
        "log_file": "fleet.log",
        "excerpt": "line one\nline two",
        "excerpt_start_line": 1,
        "excerpt_end_line": 2,
        "first_seen": NOW,
        "last_seen": NOW,
        "occurrences": 3,
        "steps": [step_data(), step_data(index=2, status="running", duration_ms=None)],
        "report": report_data(),
        "conversation": [{"question": "Why?", "answer": "Because.", "channel": "voice", "at": NOW}],
        "error": None,
    }
    return data | changes


@pytest.mark.parametrize(
    ("model", "data"),
    [(Step, step_data()), (Report, report_data()), (Incident, incident_data())],
    ids=["step", "report", "incident"],
)
def test_json_round_trip_is_lossless(model, data):
    original = model.model_validate(data)
    restored = model.model_validate_json(original.model_dump_json())
    assert restored == original
    assert restored.model_dump() == original.model_dump()
    assert original.model_dump() == data


@pytest.mark.parametrize("status", ["queued", "analyzing", "done", "failed"])
def test_documented_incident_status_is_accepted(status):
    assert Incident.model_validate(incident_data(status=status)).status == status


@pytest.mark.parametrize("status", ["open", "DONE", ""])
def test_invalid_incident_status_is_rejected(status):
    with pytest.raises(ValidationError):
        Incident.model_validate(incident_data(status=status))


def test_invalid_step_status_is_rejected():
    with pytest.raises(ValidationError):
        Step.model_validate(step_data(status="done"))


def test_occurrences_must_be_at_least_one():
    with pytest.raises(ValidationError):
        Incident.model_validate(incident_data(occurrences=0))


def property_names(node) -> set[str]:
    names: set[str] = set()
    if isinstance(node, dict):
        names |= set(node.get("properties", {}))
        for value in node.values():
            names |= property_names(value)
    elif isinstance(node, list):
        for value in node:
            names |= property_names(value)
    return names


def test_report_in_schema_has_no_server_fields():
    names = property_names(ReportIn.model_json_schema())
    assert {"summary", "root_cause", "evidence", "why", "fix", "edits", "original"} <= names
    server_only = {"quote", "diff", "notes", "incomplete", "model", "duration_ms", "created_at"}
    assert not names & server_only


def test_new_incident_id_format_and_uniqueness():
    ids = {new_incident_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(re.fullmatch(r"inc_[0-9a-f]{8}", value) for value in ids)


@pytest.mark.parametrize(("report", "confidence"), [(report_data(), "high"), (None, None)])
def test_incident_summary_from_incident(report, confidence):
    incident = Incident.model_validate(incident_data(report=report))
    summary = IncidentSummary.from_incident(incident).model_dump()
    fields = ["id", "title", "origin", "scenario_id", "status", "occurrences", "first_seen", "last_seen"]
    assert set(summary) == {*fields, "confidence"}
    assert {name: summary[name] for name in fields} == {name: getattr(incident, name) for name in fields}
    assert summary["confidence"] == confidence
