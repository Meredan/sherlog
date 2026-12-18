"""Incidents: list, detail, create, re-run, patch download (contracts/http-api.md)."""

import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from starlette.datastructures import UploadFile

from sherlog import llm
from sherlog.agent.followup import ask, record_turn
from sherlog.agent.loop import AnalysisError
from sherlog.ingest import create_incident
from sherlog.models import Incident, IncidentSummary
from sherlog.routes.meta import UPLOAD_LIMIT_BYTES

router = APIRouter(prefix="/api/incidents")

CHUNK_BYTES = 64 * 1024
# Multipart boundaries and part headers sit around the file itself.
MULTIPART_OVERHEAD_BYTES = 64 * 1024
# One text byte can become six characters in a JSON \\u escape.
JSON_BODY_LIMIT_BYTES = 6 * UPLOAD_LIMIT_BYTES + 1024


def _too_large() -> HTTPException:
    return HTTPException(413, "log is larger than 5 MB")


def _not_text() -> HTTPException:
    return HTTPException(415, "not a UTF-8 text file")


def _check_log(content: bytes) -> None:
    if len(content) > UPLOAD_LIMIT_BYTES:
        raise _too_large()
    if b"\x00" in content:
        raise _not_text()
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _not_text() from None
    if not text.strip():
        raise HTTPException(422, "log is empty")


async def _read_body(request: Request, limit: int) -> bytes:
    """Stop reading as soon as the body is longer than ``limit``."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise _too_large()
    return bytes(body)


async def _read_upload(request: Request) -> bytes:
    body = await _read_body(request, UPLOAD_LIMIT_BYTES + MULTIPART_OVERHEAD_BYTES)

    async def replay() -> dict:
        return {"type": "http.request", "body": body, "more_body": False}

    async with Request(request.scope, replay).form() as form:
        upload = form.get("file")
        if form.get("source") != "upload" or not isinstance(upload, UploadFile):
            raise HTTPException(422, "expected source=upload and a file")
        content = bytearray()
        while chunk := await upload.read(CHUNK_BYTES):
            content += chunk
            if len(content) > UPLOAD_LIMIT_BYTES:
                raise _too_large()
    return bytes(content)


async def _read_json(request: Request) -> dict:
    try:
        data = json.loads(await _read_body(request, JSON_BODY_LIMIT_BYTES))
    except (ValueError, RecursionError):
        raise HTTPException(422, "invalid JSON") from None
    if not isinstance(data, dict):
        raise HTTPException(422, "expected a JSON object")
    return data


def _sample_bytes(request: Request, scenario_id: object) -> bytes:
    scenario = next((item for item in request.app.state.scenarios if item.id == scenario_id), None)
    if scenario is None:
        raise HTTPException(404, "unknown scenario")
    # sample_log is relative to the repo root, the parent of SAMPLES_DIR.
    path = request.app.state.settings.samples_dir.resolve().parent / scenario.sample_log
    if not path.is_file():
        raise HTTPException(500, "sample log is missing")
    return path.read_bytes()


def _incident_or_404(request: Request, incident_id: str) -> Incident:
    incident = request.app.state.store.get(incident_id)
    if incident is None:
        raise HTTPException(404, "unknown incident")
    return incident


def _summary(incident: Incident) -> dict:
    return IncidentSummary.from_incident(incident).model_dump(mode="json")


@router.get("")
async def list_incidents(request: Request) -> list[IncidentSummary]:
    return [IncidentSummary.from_incident(item) for item in request.app.state.store.list()]


@router.get("/{incident_id}")
async def get_incident(request: Request, incident_id: str) -> Incident:
    return _incident_or_404(request, incident_id)


@router.post("", status_code=201)
async def add_incident(request: Request) -> dict:
    # Only these two types. Another JSON-like type could be posted cross-origin without a preflight.
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    scenario_id = None
    if content_type == "multipart/form-data":
        origin = "upload"
        content = await _read_upload(request)
    elif content_type == "application/json":
        data = await _read_json(request)
        origin = data.get("source")
        if origin == "sample":
            scenario_id = data.get("scenario_id")
            content = _sample_bytes(request, scenario_id)
        elif origin == "paste":
            text = data.get("text")
            if not isinstance(text, str):
                raise HTTPException(422, "text is required")
            try:
                content = text.encode("utf-8")
            except UnicodeEncodeError:
                raise _not_text() from None
        else:
            raise HTTPException(422, "source must be sample, paste or upload")
    else:
        raise HTTPException(422, "expected JSON or multipart/form-data")
    _check_log(content)

    state = request.app.state
    incident = await run_in_threadpool(
        create_incident, state.settings, content, origin=origin, scenario_id=scenario_id
    )
    state.store.add(incident)
    state.bus.publish("incident.created", _summary(incident))
    state.worker.enqueue(incident.id)
    return {"id": incident.id}


@router.post("/{incident_id}/analyze", status_code=202)
async def analyze_again(request: Request, incident_id: str) -> dict:
    state = request.app.state
    incident = _incident_or_404(request, incident_id)
    if incident.status in ("queued", "analyzing"):
        raise HTTPException(409, f"analysis is already {incident.status}")
    # The worker only picks up queued incidents. No await before enqueue, so a second call sees 409.
    incident.status = "queued"
    incident.steps = []
    incident.report = None
    incident.error = None
    state.store.update(incident)
    state.bus.publish("incident.updated", _summary(incident))
    state.worker.enqueue(incident.id)
    return {"id": incident.id, "status": "queued"}


@router.post("/{incident_id}/ask")
async def ask_about(request: Request, incident_id: str) -> dict:
    """One follow-up under the report. 409 until a report exists. The turn is kept on the incident."""
    incident = _incident_or_404(request, incident_id)
    data = await _read_json(request)
    question = data.get("question")
    if not isinstance(question, str) or not 1 <= len(question) <= 500:
        raise HTTPException(422, "question must be 1 to 500 characters")
    if incident.report is None:
        raise HTTPException(409, "no report yet")
    settings = request.app.state.settings
    try:
        async with llm.make_client(settings) as client:
            answer = await ask(incident, question, style="text", settings=settings, client=client)
    except AnalysisError as error:
        raise HTTPException(502, str(error)) from None
    turn = record_turn(incident, question, answer, "text")
    state = request.app.state
    state.store.update(incident)
    state.bus.publish("incident.updated", _summary(incident))
    return {"answer": answer, "turn": turn.model_dump(mode="json")}


@router.get("/{incident_id}/patch")
async def get_patch(request: Request, incident_id: str) -> Response:
    incident = _incident_or_404(request, incident_id)
    fix = incident.report.fix if incident.report else None
    if fix is None or not fix.diff:
        raise HTTPException(404, "no patch for this incident")
    filename = f"sherlog-{incident.id}.patch"
    return Response(
        content=fix.diff,
        media_type="text/x-diff; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
