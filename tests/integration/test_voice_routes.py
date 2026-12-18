"""Gate 7: voice routes, the tunnel, actions and the local join token (FR-020, FR-029, FR-031)."""

import asyncio
import base64
import json
from datetime import UTC, datetime

import pytest

from sherlog.agent.followup import clip_words, speakable, spoken_summary
from sherlog.models import Incident, ProposedFix, Report, RootCause
from tests.fake_llm.server import load_script

pytestmark = [pytest.mark.p7]

TOKEN = "voice-test-token"
AUTH = {"X-Sherlog-Token": TOKEN}
TUNNEL = "only the voice API is available through the tunnel"
VOICE_TEXT = load_script("followup_voice")["rounds"][0]["content"]
SECRET = "lk-secret-should-stay-on-this-host"


def _report(*, diff: str | None) -> Report:
    return Report(
        summary="See `agents/scraper.py` for the leak.",
        symptom="Inventory calls time out.",
        root_cause=RootCause(
            description="A connection is taken and never returned.",
            category="code",
            file="agents/scraper.py",
            line=40,
        ),
        fix=ProposedFix(explanation="Close the connection after each call.", diff=diff),
        confidence="high",
        confidence_reason="The log shows the leak.",
        model="fake",
        duration_ms=10,
        created_at=datetime(2026, 12, 18, tzinfo=UTC),
    )


def _plant(client, *, report: Report | None, incident_id: str) -> Incident:
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    incident = Incident(
        id=incident_id,
        title="Pool timed out",
        origin="watch",
        fingerprint=f"fp-{incident_id}",
        status="done" if report is not None else "failed",
        log_file=f"uploads/{incident_id}.log",
        excerpt="ERROR pool",
        excerpt_start_line=1,
        excerpt_end_line=1,
        first_seen=now,
        last_seen=now,
        report=report,
    )
    client.app.state.store.add(incident)
    return incident


def _claims(token: str) -> dict:
    part = token.split(".")[1]
    part += "=" * (-len(part) % 4)
    return json.loads(base64.urlsafe_b64decode(part))


async def _asgi(app, path: str, headers: dict, method: str = "GET") -> tuple[int, bytes]:
    """Stop at the status line unless it is 403, so a blocked stream cannot hang the test."""
    status: list[int] = []
    body = bytearray()
    delivered = False
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test")]
        + [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
    }

    async def receive():
        nonlocal delivered
        if delivered:
            await asyncio.Event().wait()
        delivered = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])
            if message["status"] != 403:
                raise AssertionError(f"{path} returned {message['status']}, expected 403")
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    await asyncio.wait_for(app(scope, receive, send), 3)
    return status[0], bytes(body)


@pytest.fixture
async def voice_app(make_client):
    return await make_client(mazed_enabled=True, voice_token=TOKEN)


@pytest.mark.parametrize("header", [{"X-Forwarded-For": "203.0.113.7"}, {"Cf-Connecting-Ip": "203.0.113.7"}])
async def test_tunnel_blocks_the_app_and_lets_latest_through(voice_app, header):
    for method, path in (
        ("GET", "/"),
        ("GET", "/api/incidents"),
        ("POST", "/api/incidents"),
        ("POST", "/api/demo/trigger/pool-exhaustion"),
    ):
        response = await voice_app.request(method, path, headers=header)
        assert response.status_code == 403, path
        assert response.json()["detail"] == TUNNEL
    status, body = await _asgi(voice_app.app, "/api/stream", header)
    assert status == 403
    assert json.loads(body)["detail"] == TUNNEL
    latest = await voice_app.get("/api/voice/latest", headers={**header, **AUTH})
    assert latest.status_code == 200


async def test_without_tunnel_headers_the_app_still_answers(voice_app):
    assert (await voice_app.get("/api/health")).status_code == 200
    assert (await voice_app.get("/api/incidents")).status_code == 200
    assert (await voice_app.get("/")).status_code == 200


async def test_missing_or_wrong_token_is_401(voice_app):
    missing = await voice_app.get("/api/voice/latest")
    assert missing.status_code == 401
    assert missing.json()["detail"] == "invalid token"
    wrong = await voice_app.get("/api/voice/latest", headers={"X-Sherlog-Token": "nope"})
    assert wrong.status_code == 401


async def test_disabled_voice_is_404(app_client):
    response = await app_client.get("/api/voice/latest", headers=AUTH)
    assert response.status_code == 404


async def test_empty_voice_token_rejects_every_request(make_client):
    client = await make_client(mazed_enabled=True, voice_token="")
    response = await client.get("/api/voice/latest", headers=AUTH)
    assert response.status_code == 401


async def test_latest_without_an_incident(voice_app):
    body = (await voice_app.get("/api/voice/latest", headers=AUTH)).json()
    assert body["incident_id"] is None
    assert body["spoken_summary"] == "No incidents have been analysed yet."


async def test_latest_with_a_report_is_a_short_summary(voice_app):
    incident = _plant(voice_app, report=_report(diff="--- a/x\n+++ b/x\n"), incident_id="inc_aaaa1111")
    body = (await voice_app.get("/api/voice/latest", headers=AUTH)).json()
    assert body["incident_id"] == incident.id
    assert body["title"] == incident.title
    assert body["status"] == "done"
    summary = body["spoken_summary"]
    assert summary == spoken_summary(incident.report)
    assert len(summary.split()) <= 60
    assert summary[-1] in ".!?"
    assert "`" not in summary
    assert "/" not in summary


async def test_voice_ask_clips_to_80_words_and_stores_a_voice_turn(voice_app, fake_llm):
    incident = _plant(voice_app, report=_report(diff=None), incident_id="inc_bbbb2222")
    fake_llm.clear()
    response = await voice_app.post(
        "/api/voice/ask",
        headers=AUTH,
        json={"question": "Why not just raise the pool size?", "incident_id": None},
    )
    assert response.status_code == 200, response.text
    answer = response.json()["answer"]
    assert answer == clip_words(speakable(VOICE_TEXT), 80)
    assert len(answer.split()) <= 80
    stored = (await voice_app.get(f"/api/incidents/{incident.id}")).json()
    assert stored["conversation"][-1]["channel"] == "voice"
    assert stored["conversation"][-1]["answer"] == answer
    request = fake_llm.requests()[-1]
    assert request["messages"][0]["content"].startswith("MODE: FOLLOWUP voice")
    assert not request.get("tools")


async def test_voice_ask_without_a_report_is_409(voice_app):
    _plant(voice_app, report=None, incident_id="inc_cccc3333")
    response = await voice_app.post(
        "/api/voice/ask", headers=AUTH, json={"question": "What broke?", "incident_id": "inc_cccc3333"}
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "no report yet"


async def test_action_requires_the_voice_token(voice_app):
    response = await voice_app.post("/api/voice/action", json={"action": "reset_fleet"})
    assert response.status_code == 401
    assert response.json()["detail"] == "invalid token"


async def test_each_voice_action(voice_app):
    incident = _plant(voice_app, report=_report(diff="--- a/x\n+++ b/x\n"), incident_id="inc_dddd4444")
    subscription = voice_app.app.state.bus.subscribe()
    patch = await voice_app.post("/api/voice/action", headers=AUTH, json={"action": "send_patch"})
    assert patch.status_code == 200, patch.text
    assert patch.json()["url"] == f"/api/incidents/{incident.id}/patch"
    names = []
    for _ in range(5):
        item = await subscription.get(0.2)
        if item is None:
            break
        names.append(item[0])
    assert "voice.patch" in names

    reset = await voice_app.post("/api/voice/action", headers=AUTH, json={"action": "reset_fleet"})
    assert reset.status_code == 200, reset.text
    assert reset.json()["action"] == "reset_fleet"
    assert isinstance(reset.json()["ok"], bool)

    rerun = await voice_app.post("/api/voice/action", headers=AUTH, json={"action": "rerun"})
    assert rerun.status_code == 200, rerun.text
    assert rerun.json()["id"] == incident.id
    assert rerun.json()["status"] == "queued"


async def test_unknown_action_is_422(voice_app):
    response = await voice_app.post("/api/voice/action", headers=AUTH, json={"action": "drop_database"})
    assert response.status_code == 422
    assert response.json()["detail"] == "unknown action"


async def test_join_token_is_404_without_livekit(voice_app):
    response = await voice_app.get("/api/voice/token", params={"incident_id": "inc_abcd1234"})
    assert response.status_code == 404


async def test_join_token_is_404_when_one_livekit_value_is_missing(make_client):
    client = await make_client(
        livekit_url="wss://example.livekit.cloud",
        livekit_api_key="lk-key",
        livekit_api_secret="",
    )
    response = await client.get("/api/voice/token", params={"incident_id": "inc_abcd1234"})
    assert response.status_code == 404


async def test_join_token_names_the_room_and_hides_the_secret(make_client):
    client = await make_client(
        livekit_url="wss://example.livekit.cloud",
        livekit_api_key="lk-key",
        livekit_api_secret=SECRET,
    )
    response = await client.get("/api/voice/token", params={"incident_id": "inc_abcd1234"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["room"] == "sherlog-inc_abcd1234"
    assert body["url"] == "wss://example.livekit.cloud"
    assert SECRET not in response.text
    claims = _claims(body["token"])
    assert claims["video"]["room"] == "sherlog-inc_abcd1234"
    assert claims["sub"] == "engineer"
    assert claims["exp"] - claims["nbf"] == 15 * 60


async def test_join_token_does_not_pass_the_tunnel(make_client):
    client = await make_client(
        mazed_enabled=True,
        voice_token=TOKEN,
        livekit_url="wss://example.livekit.cloud",
        livekit_api_key="lk-key",
        livekit_api_secret=SECRET,
    )
    header = {"X-Forwarded-For": "203.0.113.7"}
    status, body = await _asgi(client.app, "/api/voice/token", header)
    assert status == 403
    assert json.loads(body)["detail"] == TUNNEL
    latest = await client.get("/api/voice/latest", headers={**header, **AUTH})
    assert latest.status_code == 200
