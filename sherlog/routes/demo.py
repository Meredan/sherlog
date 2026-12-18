"""Break-it against the agent fleet, or a recorded log when it is down (contracts/http-api.md)."""

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request

from sherlog.scenarios import replay_lines

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/demo")
REQUEST_TIMEOUT_S = 10.0
PROBE_TIMEOUT_S = 1.0


class _Replay(Exception):
    """The first request never reached the fleet."""


def _base(url: str) -> str:
    return url.rstrip("/")


async def probe(settings) -> bool:
    """True when ``GET /health`` answers 2xx within a second."""
    try:
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_S, trust_env=False) as client:
            response = await client.get(_base(settings.demo_service_url) + "/health")
    except (httpx.HTTPError, OSError):
        return False
    return response.is_success


def _sample_path(settings, scenario) -> Path:
    return settings.samples_dir.resolve().parent / scenario.sample_log


def _append_replay(settings, scenario) -> None:
    path = settings.watch_path
    if path is None:
        return
    lines = replay_lines(_sample_path(settings, scenario), datetime.now(UTC))
    text = "\n".join(lines)
    if text and not text.endswith("\n"):
        text += "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)


async def _play(settings, scenario) -> None:
    """Run the scenario's requests. HTTP error statuses are expected and ignored."""
    base = _base(settings.demo_service_url)
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S, trust_env=False) as client:
        first = True
        for step in scenario.requests:
            if not step.method:
                if step.sleep_ms:
                    await asyncio.sleep(step.sleep_ms / 1000)
                continue
            target = base + (step.path or "")
            repeats = step.repeat if step.repeat > 0 else 1
            for _ in range(repeats):
                try:
                    await client.request(step.method, target, json=step.body)
                except (httpx.ConnectError, httpx.TimeoutException):
                    if first:
                        raise _Replay
                    logger.warning("demo request failed after the fleet had answered once")
                first = False


@router.post("/trigger/{scenario_id}")
async def trigger(request: Request, scenario_id: str) -> dict:
    state = request.app.state
    scenario = next((item for item in state.scenarios if item.id == scenario_id), None)
    if scenario is None:
        raise HTTPException(404, "unknown scenario")
    if not state.settings.watch_file:
        raise HTTPException(409, "live watch is not configured")
    watcher = state.watcher
    if watcher is not None:
        watcher.mark_trigger(scenario.id, replay=False)
    try:
        await _play(state.settings, scenario)
    except _Replay:
        if watcher is not None:
            watcher.mark_trigger(scenario.id, replay=True)
        try:
            await asyncio.to_thread(_append_replay, state.settings, scenario)
        except FileNotFoundError:
            raise HTTPException(500, "sample log is missing") from None
        return {"mode": "replay", "scenario_id": scenario.id}
    return {"mode": "live", "scenario_id": scenario.id}


@router.post("/reset")
async def reset_demo(request: Request) -> dict:
    url = _base(request.app.state.settings.demo_service_url) + "/admin/reset"
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S, trust_env=False) as client:
            await client.post(url)
    except (httpx.ConnectError, httpx.TimeoutException):
        return {"ok": False, "reason": "demo service unreachable"}
    return {"ok": True}
