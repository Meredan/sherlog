"""Voice API for the on-call agent (contracts/http-api.md, FR-020, FR-031).

``/api/voice/token`` is not a voice-agent route: the page on this machine asks for a LiveKit
join token. The tunnel middleware refuses that path. The other routes need ``X-Sherlog-Token``.
"""

import hmac
import json
from datetime import timedelta
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request

from sherlog import llm
from sherlog.agent.followup import ask, record_turn, spoken_summary
from sherlog.agent.loop import AnalysisError
from sherlog.config import Settings
from sherlog.models import Incident, IncidentSummary

router = APIRouter(prefix="/api/voice")

NO_INCIDENT = "No incidents have been analysed yet."
QUESTION_DETAIL = "question must be 1 to 500 characters"
BODY_LIMIT = 64 * 1024
RESET_TIMEOUT_S = 10.0
_ACTIONS = frozenset({"reset_fleet", "rerun", "send_patch"})


def require_voice(
    request: Request,
    x_sherlog_token: Annotated[str | None, Header()] = None,
) -> None:
    """404 when voice is off. 401 when the token is missing, empty, or wrong."""
    settings = request.app.state.settings
    if not settings.mazed_enabled:
        raise HTTPException(404, "not found")
    provided = x_sherlog_token or ""
    expected = settings.voice_token
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(401, "invalid token")


protected = APIRouter(dependencies=[Depends(require_voice)])


async def _json_object(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > BODY_LIMIT:
        raise HTTPException(413, "request is too large")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(422, "invalid JSON") from None
    if not isinstance(data, dict):
        raise HTTPException(422, "expected a JSON object")
    return data


def _question(data: dict) -> str:
    question = data.get("question")
    if not isinstance(question, str) or not 1 <= len(question) <= 500:
        raise HTTPException(422, QUESTION_DETAIL)
    return question


def _summary(incident: Incident) -> dict:
    return IncidentSummary.from_incident(incident).model_dump(mode="json")


def _store_turn(request: Request, incident: Incident, question: str, answer: str, channel: str) -> dict:
    turn = record_turn(incident, question, answer, channel)
    state = request.app.state
    state.store.update(incident)
    state.bus.publish("incident.updated", _summary(incident))
    return turn.model_dump(mode="json")


async def _answer(request: Request, incident: Incident, question: str, style: str) -> str:
    settings = request.app.state.settings
    try:
        async with llm.make_client(settings) as client:
            return await ask(incident, question, style=style, settings=settings, client=client)
    except AnalysisError as error:
        raise HTTPException(502, str(error)) from None


def _livekit_ready(settings: Settings) -> bool:
    return bool(settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret)


@protected.get("/latest")
async def latest(request: Request) -> dict:
    incident = request.app.state.store.latest_with_report()
    if incident is None or incident.report is None:
        return {"incident_id": None, "title": None, "status": None, "spoken_summary": NO_INCIDENT}
    return {
        "incident_id": incident.id,
        "title": incident.title,
        "status": incident.status,
        "spoken_summary": spoken_summary(incident.report),
    }


@protected.post("/ask")
async def ask_voice(request: Request) -> dict:
    data = await _json_object(request)
    question = _question(data)
    store = request.app.state.store
    if "incident_id" not in data or data["incident_id"] is None:
        incident = store.latest_with_report()
        if incident is None:
            raise HTTPException(409, "no report yet")
    else:
        incident_id = data["incident_id"]
        if not isinstance(incident_id, str) or not incident_id:
            raise HTTPException(422, "incident_id must be a string or null")
        incident = store.get(incident_id)
        if incident is None:
            raise HTTPException(404, "unknown incident")
        if incident.report is None:
            raise HTTPException(409, "no report yet")
    answer = await _answer(request, incident, question, "voice")
    _store_turn(request, incident, question, answer, "voice")
    return {"answer": answer}


@protected.post("/action")
async def voice_action(request: Request) -> dict:
    data = await _json_object(request)
    action = data.get("action")
    if action not in _ACTIONS:
        raise HTTPException(422, "unknown action")
    if action == "reset_fleet":
        return await _reset_fleet(request.app.state.settings)
    if action == "rerun":
        return _rerun(request)
    return _send_patch(request)


@router.get("/token")
async def join_token(request: Request, incident_id: str = "") -> dict:
    """LiveKit join token for the local page. 404 until LIVEKIT_URL, key and secret are all set."""
    settings = request.app.state.settings
    if not _livekit_ready(settings):
        raise HTTPException(404, "not found")
    if not incident_id or "/" in incident_id or ".." in incident_id or len(incident_id) > 64:
        raise HTTPException(422, "incident_id is required")
    room = f"sherlog-{incident_id}"
    try:
        from livekit import api
    except ImportError:
        raise HTTPException(404, "not found") from None
    grants = api.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True)
    token = (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity("engineer")
        .with_ttl(timedelta(minutes=15))
        .with_grants(grants)
        .to_jwt()
    )
    return {"token": token, "url": settings.livekit_url, "room": room}


async def _reset_fleet(settings: Settings) -> dict:
    """Same outcome as the Reset button. A down fleet is a result, not a server error."""
    url = settings.demo_service_url.rstrip("/") + "/admin/reset"
    try:
        async with httpx.AsyncClient(timeout=RESET_TIMEOUT_S, trust_env=False) as client:
            await client.post(url)
    except (httpx.ConnectError, httpx.TimeoutException):
        return {"ok": False, "action": "reset_fleet", "reason": "demo service unreachable"}
    return {"ok": True, "action": "reset_fleet"}


def _newest(request: Request) -> Incident:
    incidents = request.app.state.store.list()
    if not incidents:
        raise HTTPException(404, "unknown incident")
    return incidents[0]


def _rerun(request: Request) -> dict:
    """Queue another analysis of the newest incident. Sherlog still does not apply the patch."""
    state = request.app.state
    incident = _newest(request)
    if incident.status in ("queued", "analyzing"):
        raise HTTPException(409, f"analysis is already {incident.status}")
    incident.status = "queued"
    incident.steps = []
    incident.report = None
    incident.error = None
    state.store.update(incident)
    state.bus.publish("incident.updated", _summary(incident))
    state.worker.enqueue(incident.id)
    return {"action": "rerun", "id": incident.id, "status": "queued"}


def _send_patch(request: Request) -> dict:
    """Return the patch URL and tell the page to highlight that button. The code stays unapplied."""
    incident = next(
        (
            item
            for item in request.app.state.store.list()
            if item.report is not None and item.report.fix is not None and item.report.fix.diff
        ),
        None,
    )
    if incident is None:
        raise HTTPException(404, "no patch for this incident")
    url = f"/api/incidents/{incident.id}/patch"
    request.app.state.bus.publish("voice.patch", {"incident_id": incident.id, "url": url})
    return {"action": "send_patch", "incident_id": incident.id, "url": url}


router.include_router(protected)
