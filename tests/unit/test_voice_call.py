"""Gate 7: call.incoming, and the voice-agent tools without LiveKit (FR-030, PIVOT.md)."""

import asyncio
import contextlib
import inspect
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from openai import AsyncOpenAI

from sherlog.agent.grok_backend import _child_env
from sherlog.config import Settings
from sherlog.events import EventBus
from sherlog.models import Incident, ProposedFix, Report, RootCause
from sherlog.store import Store
from sherlog.voice_agent import (
    ToolError,
    ask_sherlog,
    get_latest_incident,
    rerun_analysis,
    reset_fleet,
    send_patch,
)
from sherlog.voice_call import place_call, reset_calls
from tests.conftest import REPO, wait_for
from tests.integration.test_loop_scenarios import make_incident

pytestmark = [pytest.mark.p7]

BASE = "http://sherlog.test"


@pytest.fixture(autouse=True)
def _fresh_calls():
    reset_calls()
    yield
    reset_calls()


def _incident(incident_id: str, origin: str = "watch") -> Incident:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    return Incident(
        id=incident_id,
        title="Pool timed out",
        origin=origin,
        fingerprint=f"fp-{incident_id}",
        status="done",
        log_file=f"uploads/{incident_id}.log",
        excerpt="ERROR pool",
        excerpt_start_line=1,
        excerpt_end_line=1,
        first_seen=now,
        last_seen=now,
        report=Report(
            summary="The scraper leaks one connection.",
            symptom="Inventory calls time out.",
            root_cause=RootCause(
                description="A connection is never returned.",
                category="code",
                file="agents/scraper.py",
                line=40,
            ),
            fix=ProposedFix(explanation="Close the connection after each call."),
            confidence="high",
            confidence_reason="The log shows the leak.",
            model="fake",
            duration_ms=10,
            created_at=now,
        ),
    )


def _settings(**updates) -> Settings:
    values = {"mazed_call_mode": "browser", "mazed_call_cooldown_s": 60}
    values.update(updates)
    return Settings(_env_file=None, **values)


async def _events(bus: EventBus) -> list[tuple[str, dict]]:
    subscription = bus.subscribe()
    found = []
    while True:
        item = await subscription.get(0.05)
        if item is None:
            return found
        found.append(item)


async def test_call_incoming_once_per_incident():
    bus = EventBus()
    subscription = bus.subscribe()
    incident = _incident("inc_aaaaaaaa")
    assert place_call(incident, _settings(), bus, now=1_000.0) is True
    assert place_call(incident, _settings(), bus, now=5_000.0) is False
    event, data = await subscription.get(0.2)
    assert event == "call.incoming"
    assert data["incident_id"] == incident.id
    assert len(data["spoken_summary"].split()) <= 60
    assert await subscription.get(0.05) is None


async def test_cooldown_holds_the_next_incident():
    bus = EventBus()
    subscription = bus.subscribe()
    settings = _settings(mazed_call_cooldown_s=60)
    first = _incident("inc_aaaaaaaa")
    second = _incident("inc_bbbbbbbb")
    assert place_call(first, settings, bus, now=1_000.0) is True
    assert place_call(second, settings, bus, now=1_030.0) is False
    assert place_call(second, settings, bus, now=1_060.0) is True
    assert place_call(first, settings, bus, now=2_000.0) is False
    names = []
    while True:
        item = await subscription.get(0.05)
        if item is None:
            break
        names.append(item[0])
    assert names == ["call.incoming", "call.incoming"]


async def test_off_sends_nothing():
    bus = EventBus()
    assert place_call(_incident("inc_aaaaaaaa"), _settings(mazed_call_mode="off"), bus, now=1.0) is False
    assert await _events(bus) == []


async def test_webhook_mode_sends_nothing():
    bus = EventBus()
    settings = _settings(mazed_call_mode="webhook", mazed_call_url="http://mazed.invalid/call")
    assert place_call(_incident("inc_aaaaaaaa"), settings, bus, now=1.0) is False
    assert await _events(bus) == []


async def test_a_pasted_incident_does_not_ring():
    bus = EventBus()
    incident = _incident("inc_aaaaaaaa", origin="paste")
    assert place_call(incident, _settings(), bus, now=1.0) is False
    assert await _events(bus) == []


async def test_worker_emits_one_call_after_a_watched_incident(settings_tmp):
    settings = settings_tmp.model_copy(update={"mazed_call_mode": "browser"})
    store = Store(settings.data_dir)
    store.load()
    incident = make_incident(
        settings, Path(REPO) / "samples" / "logs" / "healthy.log", origin="watch"
    )
    store.add(incident)
    bus = EventBus()
    subscription = bus.subscribe()
    from sherlog.worker import Worker

    worker = Worker(
        settings,
        store,
        bus,
        AsyncOpenAI(base_url=settings.llm_base_url, api_key="test", timeout=30, max_retries=0),
    )
    task = asyncio.create_task(worker.run_forever())
    try:
        await wait_for(lambda: store.get(incident.id).status == "done", timeout=20)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    names = [name for name, _data in await _events_from(subscription)]
    assert names.count("call.incoming") == 1


async def _events_from(subscription) -> list[tuple[str, dict]]:
    found = []
    while True:
        item = await subscription.get(0.05)
        if item is None:
            return found
        found.append(item)


def test_grok_child_does_not_receive_voice_secrets(monkeypatch):
    monkeypatch.setenv("MAZED_API_KEY", "super-secret")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "lk-secret")
    monkeypatch.setenv("VOICE_TOKEN", "voice-secret")
    monkeypatch.setenv("SHERLOG_URL", "http://127.0.0.1:8000")
    env = _child_env(Settings(_env_file=None, grok_home="/tmp/grok-home"))
    assert env is not None
    assert env["HOME"] == "/tmp/grok-home"
    assert "MAZED_API_KEY" not in env
    assert "LIVEKIT_API_SECRET" not in env
    assert "VOICE_TOKEN" not in env
    assert "SHERLOG_URL" not in env


def test_import_does_not_load_the_mazed_plugin():
    import sherlog.voice_agent as voice_agent

    assert "livekit.plugins.mazed" not in sys.modules
    assert voice_agent.INSTRUCTIONS.startswith(
        "You are Sherlog, the on-call engineer for an AI agent fleet."
    )
    source = inspect.getsource(voice_agent.entrypoint)
    assert "import livekit.plugins.mazed" in source
    assert 'voice="sophie"' in source


async def test_tools_send_the_token(monkeypatch, respx_mock):
    monkeypatch.setenv("SHERLOG_URL", BASE)
    monkeypatch.setenv("VOICE_TOKEN", "sekret")
    latest = respx_mock.get(BASE + "/api/voice/latest").mock(
        return_value=httpx.Response(200, json={"spoken_summary": "The pool leaked."})
    )
    ask = respx_mock.post(BASE + "/api/voice/ask").mock(
        return_value=httpx.Response(200, json={"answer": "Because it leaked."})
    )
    respx_mock.post(BASE + "/api/voice/action").mock(
        side_effect=[
            httpx.Response(200, json={"ok": True, "action": "reset_fleet"}),
            httpx.Response(200, json={"action": "rerun", "status": "queued"}),
            httpx.Response(200, json={"action": "send_patch", "url": "/api/incidents/inc_aaaaaaaa/patch"}),
        ]
    )
    assert await get_latest_incident() == "The pool leaked."
    assert latest.calls.last.request.headers["X-Sherlog-Token"] == "sekret"
    assert await ask_sherlog("Why?") == "Because it leaked."
    assert json.loads(ask.calls.last.request.content) == {"question": "Why?", "incident_id": None}
    assert ask.calls.last.request.headers["X-Sherlog-Token"] == "sekret"
    assert await reset_fleet() == "Done: reset_fleet."
    assert await rerun_analysis() == "The analysis is running again."
    assert await send_patch() == "The patch is ready at /api/incidents/inc_aaaaaaaa/patch."
    actions = [
        json.loads(call.request.content)["action"]
        for call in respx_mock.calls
        if call.request.url.path == "/api/voice/action"
    ]
    assert actions == ["reset_fleet", "rerun", "send_patch"]
    for call in respx_mock.calls:
        assert call.request.headers["X-Sherlog-Token"] == "sekret"


async def test_tool_result_stays_under_two_kilobytes(monkeypatch, respx_mock):
    monkeypatch.setenv("SHERLOG_URL", BASE)
    monkeypatch.setenv("VOICE_TOKEN", "sekret")
    respx_mock.get(BASE + "/api/voice/latest").mock(
        return_value=httpx.Response(200, json={"spoken_summary": "word " * 2000})
    )
    text = await get_latest_incident()
    assert len(text.encode("utf-8")) < 2048
    assert text.endswith("…")


@pytest.mark.parametrize("status", [401, 500])
async def test_tool_errors_are_short_sentences(monkeypatch, respx_mock, status):
    monkeypatch.setenv("SHERLOG_URL", BASE)
    monkeypatch.setenv("VOICE_TOKEN", "sekret")
    respx_mock.get(BASE + "/api/voice/latest").mock(
        return_value=httpx.Response(status, json={"detail": "no"})
    )
    with pytest.raises(ToolError) as caught:
        await get_latest_incident()
    message = str(caught.value)
    assert len(message) < 120
    assert "sekret" not in message
    if status == 401:
        assert "token" in message
    else:
        assert "failed" in message
