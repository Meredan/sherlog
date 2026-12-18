"""Sherlog HTTP application.

The lifespan loads the store, checks the LLM, and runs the analysis worker.
When ``WATCH_FILE`` is set it also tails that file.
"""

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.responses import JSONResponse

from sherlog import llm
from sherlog.config import Settings, get_settings
from sherlog.events import EventBus
from sherlog.routes import demo, incidents, meta, stream, voice
from sherlog.scenarios import load_scenarios
from sherlog.store import Store
from sherlog.watcher import Watcher
from sherlog.worker import Worker

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
LLM_CHECK_INTERVAL_S = 60.0
STATUS_INTERVAL_S = 10.0
DEMO_CHECK_INTERVAL_S = 10.0
TUNNEL_HEADERS = {"x-forwarded-for", "x-forwarded-host", "forwarded", "cf-connecting-ip", "cf-ray"}


class TunnelBlock:
    """A tunneled request may only reach ``/api/voice/*`` (contracts/http-api.md)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            names = {key.decode("latin-1").lower() for key, _ in scope.get("headers", [])}
            tunneled = bool(names & TUNNEL_HEADERS) or any(name.startswith("ngrok-") for name in names)
            # scope["path"] is already decoded; unquote also covers a raw ASGI test that passes "%2e%2e".
            path = unquote(scope.get("path") or "")
            # /api/voice/token mints a LiveKit join token. It stays on this machine.
            voice_path = path.startswith("/api/voice/") and ".." not in path.split("/")
            join_token = path.rstrip("/") == "/api/voice/token"
            if tunneled and not (voice_path and not join_token):
                response = JSONResponse(
                    {"detail": "only the voice API is available through the tunnel"},
                    status_code=403,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


async def _every(interval_s: float, action) -> None:
    while True:
        await asyncio.sleep(interval_s)
        await action()


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings if settings is not None else get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.store.load()

        async def check_llm() -> None:
            app.state.llm_status = await llm.check(resolved)

        async def publish_status() -> None:
            app.state.bus.publish("status", app.state.get_status())

        async def check_demo() -> None:
            app.state.demo_reachable = await demo.probe(resolved)

        await check_llm()
        await check_demo()
        if resolved.mazed_enabled and not resolved.voice_token:
            logger.warning("MAZED_ENABLED is set but VOICE_TOKEN is empty; voice requests will be rejected")
        # Plain tasks, not a TaskGroup: tests enter and leave the lifespan on different tasks.
        async with llm.make_client(resolved) as client:
            app.state.worker = Worker(resolved, app.state.store, app.state.bus, client)
            watcher = None
            if resolved.watch_path is not None:
                watcher = Watcher(resolved, app.state.store, app.state.bus, app.state.worker)
                app.state.watch_active = True
            app.state.watcher = watcher
            tasks = [
                asyncio.create_task(app.state.worker.run_forever()),
                asyncio.create_task(_every(LLM_CHECK_INTERVAL_S, check_llm)),
                asyncio.create_task(_every(STATUS_INTERVAL_S, publish_status)),
                asyncio.create_task(_every(DEMO_CHECK_INTERVAL_S, check_demo)),
            ]
            if watcher is not None:
                tasks.append(asyncio.create_task(watcher.run_forever()))
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                for task in tasks:
                    with contextlib.suppress(asyncio.CancelledError):
                        await task

    app = FastAPI(title="Sherlog", lifespan=lifespan)
    app.state.settings = resolved
    app.state.store = Store(resolved.data_dir)
    app.state.bus = EventBus()
    app.state.scenarios = load_scenarios(resolved.samples_dir)
    app.state.llm_status = {
        "configured": resolved.llm_configured,
        "model": resolved.llm_model,
        "reachable": False,
        "model_known": False,
    }
    app.state.watch_active = False
    app.state.demo_reachable = False
    app.state.watcher = None

    def get_status() -> dict:
        status = app.state.llm_status
        return {
            "llm": {
                "configured": resolved.llm_configured,
                "model": resolved.llm_model,
                "reachable": bool(status.get("reachable")),
            },
            "watch": {"active": app.state.watch_active, "file": resolved.watch_file},
            "demo_service": {"reachable": app.state.demo_reachable},
            "voice": {"enabled": resolved.mazed_enabled},
        }

    app.state.get_status = get_status
    app.add_middleware(TunnelBlock)
    app.include_router(meta.router)
    app.include_router(incidents.router)
    app.include_router(demo.router)
    app.include_router(stream.router)
    app.include_router(voice.router)
    # After the API routes, or the static mount would swallow /api.
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app
