"""Sherlog HTTP application.

Phase 1 only answers ``GET /api/health``. Later phases attach the store, the
event bus and the routes. ``reachable`` and ``active`` stay false until those
checks exist.
"""

from fastapi import FastAPI

from sherlog.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings if settings is not None else get_settings()
    app = FastAPI(title="Sherlog")
    app.state.settings = resolved

    @app.get("/api/health")
    def health() -> dict:
        return {
            "llm": {
                "configured": resolved.llm_configured,
                "model": resolved.llm_model,
                "reachable": False,
            },
            "watch": {"active": False, "file": resolved.watch_file},
            "demo_service": {"reachable": False},
            "voice": {"enabled": resolved.mazed_enabled},
        }

    return app
