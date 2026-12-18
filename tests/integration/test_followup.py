"""Gate 7: typed follow-up on a finished incident (FR-019)."""

import json
from datetime import UTC, datetime

import pytest

from sherlog.models import Evidence, Incident, ProposedFix, Report, RootCause
from tests.fake_llm.server import load_script

pytestmark = [pytest.mark.p7]

SUMMARY = "The scraper leaks one connection."
QUOTE = "conn = pool.acquire()"
ANSWER = load_script("followup_text")["rounds"][0]["content"]


def _report() -> Report:
    return Report(
        summary=SUMMARY,
        symptom="Inventory calls time out.",
        root_cause=RootCause(
            description="A connection is taken and never returned.",
            category="code",
            file="agents/scraper.py",
            line=40,
        ),
        evidence=[
            Evidence(
                kind="source",
                file="agents/scraper.py",
                start_line=40,
                end_line=41,
                why="The connection is not closed.",
                quote=QUOTE,
            )
        ],
        fix=ProposedFix(explanation="Close the connection after each call.", diff="--- a/x\n+++ b/x\n"),
        confidence="high",
        confidence_reason="The log shows the leak.",
        model="fake",
        duration_ms=10,
        created_at=datetime(2026, 12, 18, tzinfo=UTC),
    )


def _plant(client, *, report: Report | None, incident_id: str = "inc_abcd1234") -> Incident:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    incident = Incident(
        id=incident_id,
        title="Pool timed out",
        origin="sample",
        fingerprint="fp-followup",
        status="done" if report is not None else "failed",
        log_file=f"uploads/{incident_id}.log",
        excerpt="ERROR pool",
        excerpt_start_line=1,
        excerpt_end_line=1,
        first_seen=now,
        last_seen=now,
        report=report,
        error=None if report is not None else "no report",
    )
    client.app.state.store.add(incident)
    return incident


async def test_ask_stores_a_text_turn_and_sends_no_tools(app_client, fake_llm):
    incident = _plant(app_client, report=_report())
    fake_llm.clear()
    subscription = app_client.app.state.bus.subscribe()
    response = await app_client.post(
        f"/api/incidents/{incident.id}/ask",
        json={"question": "Why was the pool exhausted?"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["answer"] == ANSWER
    assert body["turn"]["channel"] == "text"
    assert body["turn"]["question"] == "Why was the pool exhausted?"
    assert body["turn"]["answer"] == ANSWER

    stored = (await app_client.get(f"/api/incidents/{incident.id}")).json()
    assert stored["conversation"][-1]["channel"] == "text"
    assert stored["conversation"][-1]["answer"] == ANSWER

    [request] = fake_llm.requests()
    assert not request.get("tools")
    assert request["messages"][0]["content"].startswith("MODE: FOLLOWUP text")
    user = request["messages"][1]["content"]
    assert SUMMARY in user
    assert QUOTE in user
    assert "Why was the pool exhausted?" in user
    assert '"diff"' not in user

    names = []
    for _ in range(5):
        item = await subscription.get(0.2)
        if item is None:
            break
        names.append(item[0])
    assert "incident.updated" in names

    again = await app_client.post(
        f"/api/incidents/{incident.id}/ask",
        json={"question": "What should we change?"},
    )
    assert again.status_code == 200, again.text
    second = fake_llm.requests()[1]["messages"][1]["content"]
    assert ANSWER in second
    assert "What should we change?" in second
    assert len((await app_client.get(f"/api/incidents/{incident.id}")).json()["conversation"]) == 2


async def test_ask_without_a_report_is_409(app_client):
    incident = _plant(app_client, report=None, incident_id="inc_bbbb2222")
    response = await app_client.post(
        f"/api/incidents/{incident.id}/ask", json={"question": "What broke?"}
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "no report yet"


async def test_ask_rejects_a_question_over_500_characters(app_client):
    incident = _plant(app_client, report=_report(), incident_id="inc_cccc3333")
    response = await app_client.post(
        f"/api/incidents/{incident.id}/ask", json={"question": "x" * 501}
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "question must be 1 to 500 characters"


async def test_a_secret_in_the_question_is_redacted_before_the_model(app_client, fake_llm):
    incident = _plant(app_client, report=_report(), incident_id="inc_dddd4444")
    fake_llm.clear()
    response = await app_client.post(
        f"/api/incidents/{incident.id}/ask",
        json={"question": "Where is password=hunter2 used?"},
    )
    assert response.status_code == 200, response.text
    assert "hunter2" not in json.dumps(fake_llm.requests())
    stored = (await app_client.get(f"/api/incidents/{incident.id}")).json()
    assert "hunter2" not in stored["conversation"][-1]["question"]
    assert "[REDACTED]" in stored["conversation"][-1]["question"]
