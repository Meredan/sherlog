"""Gate 3: /api/config, /api/health and the lifespan wiring."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sherlog.models import Incident
from sherlog.scenarios import load_scenarios
from sherlog.store import Store
from tests.conftest import REPO, wait_for

pytestmark = [pytest.mark.p3]

SCENARIOS = [
    {"id": "missing-address", "title": "Missing address", "button_label": "Missing address"},
    {"id": "bad-config", "title": "Bad config", "button_label": "Bad config"},
    {"id": "pool-exhaustion", "title": "Pool exhaustion", "button_label": "Exhaust DB pool"},
]
SNIPPET = '<div id="mazed-test">voice</div>'


def _write_scenarios(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    payload = []
    for item in SCENARIOS:
        payload.append(
            {
                **item,
                "requests": [{"method": "GET", "path": "/health"}],
                "sample_log": f"samples/logs/{item['id']}.log",
                "expected": {
                    "root_cause_file": "tools/crm.py",
                    "category": "code",
                    "must_mention": ["address"],
                    "must_not_blame": None,
                },
            }
        )
    path = directory / "scenarios.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return directory


async def _get(client, path: str) -> dict:
    response = await client.get(path)
    assert response.status_code == 200, response.text
    return response.json()


def test_load_scenarios_without_a_file_is_empty(tmp_path):
    assert load_scenarios(tmp_path) == []


def test_recorded_scenarios_file_when_phase_2_has_written_it():
    path = REPO / "samples" / "scenarios.json"
    if not path.is_file():
        return
    loaded = load_scenarios(path.parent)
    assert [item.id for item in loaded] == [item["id"] for item in SCENARIOS]
    assert [item.button_label for item in loaded] == [item["button_label"] for item in SCENARIOS]


async def test_config_lists_three_scenarios_and_hides_embed_html_by_default(make_client, tmp_path):
    client = await make_client(samples_dir=_write_scenarios(tmp_path / "samples"))
    config = await _get(client, "/api/config")
    assert config["scenarios"] == SCENARIOS
    assert config["mazed"] == {"enabled": False, "embed_html": None}
    assert config["limits"] == {"max_steps": 15, "upload_bytes": 5242880}


async def test_embed_html_is_absent_while_mazed_is_off(make_client, tmp_path):
    client = await make_client(
        samples_dir=_write_scenarios(tmp_path / "samples"),
        mazed_enabled=False,
        mazed_embed_html=SNIPPET,
        voice_token="s3-voice-value",
    )
    config = await _get(client, "/api/config")
    assert config["mazed"] == {"enabled": False, "embed_html": None}
    assert "s3-voice-value" not in json.dumps(config)


async def test_embed_html_is_present_only_when_mazed_is_on(make_client, tmp_path):
    client = await make_client(
        samples_dir=_write_scenarios(tmp_path / "samples"),
        mazed_enabled=True,
        mazed_embed_html=SNIPPET,
        voice_token="s3-voice-value",
    )
    body = await _get(client, "/api/config")
    assert body["mazed"] == {"enabled": True, "embed_html": SNIPPET}
    assert (await _get(client, "/api/health"))["voice"] == {"enabled": True}


async def test_config_follows_max_steps_and_a_missing_samples_dir(make_client, tmp_path):
    client = await make_client(max_steps=7, samples_dir=tmp_path / "no-samples")
    config = await _get(client, "/api/config")
    assert config["limits"]["max_steps"] == 7
    assert config["scenarios"] == []


async def test_health_uses_the_last_llm_check(app_client):
    async def reachable():
        health = await _get(app_client, "/api/health")
        return health if health["llm"]["reachable"] else None

    health = await wait_for(reachable)
    assert health["llm"] == {"configured": True, "model": "fake-sherlog", "reachable": True}
    assert health["watch"] == {"active": False, "file": ""}
    assert health["demo_service"] == {"reachable": False}
    assert health["voice"] == {"enabled": False}


async def test_health_without_a_key_does_not_claim_the_model_is_reachable(make_client):
    client = await make_client(llm_api_key="")
    health = await _get(client, "/api/health")
    assert health["llm"]["configured"] is False
    assert health["llm"]["reachable"] is False


async def test_health_does_not_call_the_llm_on_every_request(make_client):
    hits = []

    async def handle(reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        hits.append(head.split(b"\r\n", 1)[0])
        body = json.dumps({"object": "list", "data": [{"id": "fake-sherlog", "object": "model"}]}).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()

    server = await asyncio_server(handle)
    try:
        client = await make_client(llm_base_url=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1")

        async def reachable():
            return (await _get(client, "/api/health"))["llm"]["reachable"]

        await wait_for(reachable)
        calls_after_start = len(hits)
        for _ in range(5):
            await _get(client, "/api/health")
        assert calls_after_start >= 1
        assert len(hits) == calls_after_start
    finally:
        server.close()


async def test_lifespan_turns_analyzing_into_failed(make_client, settings_tmp):
    moment = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
    saved = Store(settings_tmp.data_dir)
    saved.load()
    saved.add(
        Incident(
            id="inc_0000abcd",
            title="Boom",
            origin="paste",
            fingerprint="fp",
            status="analyzing",
            log_file="uploads/inc_0000abcd.log",
            excerpt="boom",
            excerpt_start_line=1,
            excerpt_end_line=1,
            first_seen=moment,
            last_seen=moment,
        )
    )
    client = await make_client()
    loaded = client.app.state.store.get("inc_0000abcd")
    assert loaded is not None
    assert loaded.status == "failed"
    assert loaded.error == "interrupted by restart"


async def test_static_page_is_served_and_api_routes_stay_json(app_client):
    page = await app_client.get("/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert "Sherlog" in page.text
    health = await app_client.get("/api/health")
    assert health.headers["content-type"].startswith("application/json")


def asyncio_server(handle):
    import asyncio

    return asyncio.start_server(handle, "127.0.0.1", 0)
