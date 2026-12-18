"""Gate 1: the app starts and GET /api/health matches contracts/http-api.md."""

import httpx
import pytest

from sherlog.config import get_settings
from sherlog.main import create_app
from tests.conftest import free_port

pytestmark = [pytest.mark.p1]


def assert_health_shape(response: httpx.Response) -> None:
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"llm", "watch", "demo_service", "voice"}
    assert set(body["llm"]) == {"configured", "model", "reachable"}
    assert set(body["watch"]) == {"active", "file"}
    assert set(body["demo_service"]) == {"reachable"}
    assert set(body["voice"]) == {"enabled"}
    for section, key in [
        ("llm", "configured"),
        ("llm", "reachable"),
        ("watch", "active"),
        ("demo_service", "reachable"),
        ("voice", "enabled"),
    ]:
        assert isinstance(body[section][key], bool), f"{section}.{key}"


async def test_health_returns_the_four_keys(app_client):
    assert_health_shape(await app_client.get("/api/health"))


async def test_create_app_without_arguments_uses_environment(fake_llm, tmp_path, monkeypatch):
    for name, value in {
        "SHERLOG_ENV_FILE": "",
        "LOG_DIR": str(tmp_path / "logs"),
        "DATA_DIR": str(tmp_path / "data"),
        "WATCH_FILE": "",
        "LLM_BASE_URL": fake_llm.base_url,
        "LLM_API_KEY": "test",
        "LLM_MODEL": "fake-sherlog",
        "DEMO_SERVICE_URL": f"http://127.0.0.1:{free_port()}",
    }.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()

    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert_health_shape(await client.get("/api/health"))
