"""Shared fixtures for every phase (guides/phase-1.md)."""

import asyncio
import contextlib
import inspect
import os
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from sherlog.config import Settings, get_settings
from sherlog.main import create_app
from tests.fake_llm.server import create_fake_app

REPO = Path(__file__).resolve().parents[1]
PHASE_MARKERS = [f"p{i}" for i in range(1, 10)]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def wait_for(predicate, timeout: float = 5.0, interval: float = 0.02):
    """Wait until ``predicate()`` is truthy. Async predicates are awaited."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if inspect.isawaitable(value):
            value = await value
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f"condition not met within {timeout}s, last value: {value!r}")
        await asyncio.sleep(interval)


def pytest_collection_finish(session):
    items = session.items
    session.config._sherlog_selected = {
        marker for item in items for marker in PHASE_MARKERS if item.get_closest_marker(marker)
    }
    e2e_selected = any(
        item.get_closest_marker("e2e") or "e2e" in Path(str(item.path)).parts for item in items
    )
    browser = session.config.getoption("--browser", default=None)
    if e2e_selected and browser != ["firefox"]:
        pytest.exit(
            "E2E tests need --browser firefox (never Chromium). Without a browser: -m 'not e2e'",
            returncode=2,
        )


def pytest_sessionfinish(session, exitstatus):
    required = os.environ.get("SHERLOG_REQUIRE_MARKERS", "").split()
    selected = getattr(session.config, "_sherlog_selected", set())
    missing = [marker for marker in required if marker not in selected]
    if missing:
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(f"GATE: no tests selected for marker(s): {' '.join(missing)}", red=True)
        session.exitstatus = 1


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """No test sees a real ``.env`` or Sherlog variables from the shell."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.delenv("SHERLOG_ENV_FILE", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class FakeLLM:
    def __init__(self, url: str):
        self.url = url
        self.base_url = url + "/v1"

    def requests(self) -> list[dict]:
        return httpx.get(self.url + "/_fake/requests", timeout=10).json()

    def clear(self) -> None:
        httpx.delete(self.url + "/_fake/requests", timeout=10)


@pytest.fixture(scope="session")
def _fake_server():
    port = free_port()
    config = uvicorn.Config(create_fake_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("fake LLM did not start")
        time.sleep(0.01)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def fake_llm(_fake_server, tmp_path, monkeypatch) -> FakeLLM:
    (tmp_path / "logs").mkdir(exist_ok=True)
    (tmp_path / "data" / "uploads").mkdir(parents=True, exist_ok=True)
    # Fleet root (PIVOT.md). Phase 2 creates the directory; scripts read it per request.
    monkeypatch.setenv("FAKE_SOURCE_DIR", str(REPO / "fleet"))
    monkeypatch.setenv("FAKE_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FAKE_DATA_DIR", str(tmp_path / "data"))
    fake = FakeLLM(_fake_server)
    fake.clear()
    return fake


@pytest.fixture
def settings_tmp(tmp_path, fake_llm) -> Settings:
    return Settings(
        _env_file=None,
        log_dir=tmp_path / "logs",
        data_dir=tmp_path / "data",
        source_dir=REPO / "fleet",
        samples_dir=REPO / "samples",
        watch_file="",
        llm_base_url=fake_llm.base_url,
        llm_model="fake-sherlog",
        llm_api_key="test",
        watch_poll_s=0.05,
        watch_silence_s=0.1,
        watch_debounce_s=0.15,
        watch_cooldown_s=5,
        run_timeout_s=10,
        force_finish_extra_s=2,
    )


@pytest.fixture
async def make_client(settings_tmp):
    """``client = await make_client(**overrides)`` starts the app lifespan and sets ``client.app``."""
    async with contextlib.AsyncExitStack() as stack:

        async def factory(**overrides) -> httpx.AsyncClient:
            app = create_app(settings_tmp.model_copy(update=overrides))
            await stack.enter_async_context(app.router.lifespan_context(app))
            transport = httpx.ASGITransport(app=app)
            client = await stack.enter_async_context(
                httpx.AsyncClient(transport=transport, base_url="http://test")
            )
            client.app = app
            return client

        yield factory


@pytest.fixture
async def app_client(make_client) -> httpx.AsyncClient:
    return await make_client()
