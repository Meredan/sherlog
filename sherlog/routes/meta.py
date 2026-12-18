"""Health and config (contracts/http-api.md)."""

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api")

UPLOAD_LIMIT_BYTES = 5 * 1024 * 1024


@router.get("/health")
async def health(request: Request) -> dict:
    return request.app.state.get_status()


@router.get("/config")
async def config(request: Request) -> dict:
    settings = request.app.state.settings
    enabled = settings.mazed_enabled
    return {
        "scenarios": [
            {"id": scenario.id, "title": scenario.title, "button_label": scenario.button_label}
            for scenario in request.app.state.scenarios
        ],
        "mazed": {
            "enabled": enabled,
            "embed_html": (settings.mazed_embed_html or None) if enabled else None,
        },
        "limits": {"max_steps": settings.max_steps, "upload_bytes": UPLOAD_LIMIT_BYTES},
    }
