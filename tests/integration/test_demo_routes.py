"""Gate 6: break-it live, replay, and reset (contracts/http-api.md)."""

from pathlib import Path

import httpx
import pytest
import respx

from tests.conftest import wait_for

pytestmark = [pytest.mark.p6]

FLEET = "http://fleet.example"


def _mock(fake_llm):
    router = respx.mock(assert_all_mocked=False, assert_all_called=False)
    router.route(url__startswith=fake_llm.base_url).pass_through()
    return router


async def _started(client):
    await wait_for(lambda: client.app.state.watcher._started)


async def test_pool_trigger_calls_scrape_three_times_then_inventory(make_client, fake_llm):
    client = await make_client(watch_file="fleet.log", demo_service_url=FLEET)
    seen: list[tuple[str, str]] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(500, json={"detail": "expected"})

    with _mock(fake_llm) as router:
        router.route(url__startswith=FLEET).mock(side_effect=record)
        response = await client.post("/api/demo/trigger/pool-exhaustion")

    assert response.status_code == 200, response.text
    assert response.json() == {"mode": "live", "scenario_id": "pool-exhaustion"}
    assert seen == [
        ("POST", "/scrape"),
        ("POST", "/scrape"),
        ("POST", "/scrape"),
        ("GET", "/inventory/A-100"),
    ]


async def test_connection_error_replays_into_the_watched_file(make_client, fake_llm, settings_tmp):
    client = await make_client(watch_file="fleet.log", demo_service_url=FLEET)
    await _started(client)
    path = Path(settings_tmp.log_dir) / "fleet.log"
    before = path.stat().st_size if path.exists() else 0

    with _mock(fake_llm) as router:
        router.route(url__startswith=FLEET).mock(side_effect=httpx.ConnectError("refused"))
        response = await client.post("/api/demo/trigger/missing-address")

    assert response.status_code == 200, response.text
    assert response.json() == {"mode": "replay", "scenario_id": "missing-address"}
    assert path.stat().st_size > before
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n")
    assert "TypeError" in text

    async def replayed():
        found = [item for item in client.app.state.store.list() if item.origin == "replay"]
        return found[0] if found else None

    incident = await wait_for(replayed, timeout=3)
    assert incident.scenario_id == "missing-address"


async def test_reset_reports_success_and_an_unreachable_fleet(make_client, fake_llm):
    client = await make_client(watch_file="fleet.log", demo_service_url=FLEET)
    with _mock(fake_llm) as router:
        router.post(f"{FLEET}/admin/reset").mock(return_value=httpx.Response(200, json={"released": 2}))
        ok = await client.post("/api/demo/reset")
        router.post(f"{FLEET}/admin/reset").mock(side_effect=httpx.ConnectError("down"))
        down = await client.post("/api/demo/reset")

    assert ok.status_code == 200
    assert ok.json() == {"ok": True}
    assert down.status_code == 200
    assert down.json() == {"ok": False, "reason": "demo service unreachable"}


async def test_unknown_scenario_is_404(app_client):
    response = await app_client.post("/api/demo/trigger/not-a-scenario")
    assert response.status_code == 404
    assert response.json()["detail"] == "unknown scenario"


async def test_trigger_without_a_watch_file_is_409(make_client):
    client = await make_client(watch_file="")
    response = await client.post("/api/demo/trigger/missing-address")
    assert response.status_code == 409
    assert response.json()["detail"] == "live watch is not configured"
