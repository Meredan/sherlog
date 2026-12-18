"""Pydantic models stored by Sherlog and sent to the model as tool arguments."""

import secrets
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Origin = Literal["watch", "replay", "sample", "paste", "upload"]
IncidentStatus = Literal["queued", "analyzing", "done", "failed"]
LogLevel = Literal["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"]
StepStatus = Literal["running", "ok", "error"]
Category = Literal["code", "config", "resource", "dependency", "data", "unknown"]
Confidence = Literal["high", "medium", "low"]
EvidenceKind = Literal["log", "source"]
Channel = Literal["text", "voice"]


def new_incident_id() -> str:
    return f"inc_{secrets.token_hex(4)}"


class LogEvent(BaseModel):
    file: str
    start_line: int
    end_line: int
    timestamp: datetime | None = None
    level: LogLevel | None = None
    logger: str | None = None
    message: str
    stack: list[str] = Field(default_factory=list)
    exception_class: str | None = None
    app_frame: str | None = None


class Step(BaseModel):
    index: int
    tool: str
    args_summary: str
    result_summary: str
    result_preview: str
    status: StepStatus
    duration_ms: int | None = None


class RootCause(BaseModel):
    description: str
    category: Category
    file: str | None = None
    line: int | None = None


class EvidenceIn(BaseModel):
    kind: EvidenceKind
    file: str
    start_line: int
    end_line: int
    why: str


class Evidence(EvidenceIn):
    quote: str


class Edit(BaseModel):
    path: str
    start_line: int
    end_line: int
    original: str
    replacement: str


class ProposedFixIn(BaseModel):
    explanation: str
    edits: list[Edit] = Field(default_factory=list)


class ProposedFix(ProposedFixIn):
    diff: str | None = None
    notes: list[str] = Field(default_factory=list)


class ReportIn(BaseModel):
    summary: str
    no_failure_found: bool = False
    symptom: str
    root_cause: RootCause
    evidence: list[EvidenceIn] = Field(default_factory=list)
    fix: ProposedFixIn | None = None
    confidence: Confidence
    confidence_reason: str
    open_questions: list[str] = Field(default_factory=list)


class Report(ReportIn):
    # ``model`` is the model id stored on the report. It is not a pydantic reserved name.
    model_config = ConfigDict(protected_namespaces=())

    evidence: list[Evidence] = Field(default_factory=list)
    fix: ProposedFix | None = None
    incomplete: bool = False
    model: str
    duration_ms: int
    created_at: datetime


class Turn(BaseModel):
    question: str
    answer: str
    channel: Channel
    at: datetime


class Incident(BaseModel):
    id: str
    title: str
    origin: Origin
    scenario_id: str | None = None
    fingerprint: str
    status: IncidentStatus
    log_file: str
    excerpt: str
    excerpt_start_line: int
    excerpt_end_line: int
    first_seen: datetime
    last_seen: datetime
    occurrences: int = Field(default=1, ge=1)
    steps: list[Step] = Field(default_factory=list)
    report: Report | None = None
    conversation: list[Turn] = Field(default_factory=list)
    error: str | None = None


class IncidentSummary(BaseModel):
    id: str
    title: str
    origin: Origin
    scenario_id: str | None
    status: IncidentStatus
    occurrences: int
    first_seen: datetime
    last_seen: datetime
    confidence: Confidence | None

    @classmethod
    def from_incident(cls, incident: Incident) -> "IncidentSummary":
        confidence = incident.report.confidence if incident.report is not None else None
        return cls(
            id=incident.id,
            title=incident.title,
            origin=incident.origin,
            scenario_id=incident.scenario_id,
            status=incident.status,
            occurrences=incident.occurrences,
            first_seen=incident.first_seen,
            last_seen=incident.last_seen,
            confidence=confidence,
        )


class ScenarioStep(BaseModel):
    """One scripted request, or a pause when only ``sleep_ms`` is set."""

    method: str | None = None
    path: str | None = None
    body: dict | None = None
    repeat: int = 1
    sleep_ms: int | None = None


class ScenarioExpected(BaseModel):
    root_cause_file: str
    category: Category
    must_mention: list[str]
    must_not_blame: str | None = None


class Scenario(BaseModel):
    id: str
    title: str
    button_label: str
    requests: list[ScenarioStep]
    sample_log: str
    expected: ScenarioExpected
