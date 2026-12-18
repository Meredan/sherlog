"""One analysis at a time (guides/phase-4.md).

Only the worker changes an incident's status. A run cancelled by shutdown stays ``analyzing`` in the
backup; the next start turns that into ``failed`` with ``interrupted by restart``.
"""

import asyncio
import logging

from openai import AsyncOpenAI

from sherlog.agent.loop import AnalysisError, run_analysis
from sherlog.config import Settings
from sherlog.events import EventBus
from sherlog.models import Incident, IncidentSummary, Report, Step
from sherlog.store import Store
from sherlog.voice_call import place_call

logger = logging.getLogger(__name__)


class Worker:
    def __init__(self, settings: Settings, store: Store, bus: EventBus, client: AsyncOpenAI):
        self._settings = settings
        self._store = store
        self._bus = bus
        self._client = client
        self._queue: asyncio.Queue[str] = asyncio.Queue()

    def enqueue(self, incident_id: str) -> None:
        self._queue.put_nowait(incident_id)

    async def run_forever(self) -> None:
        queued = [incident for incident in self._store.list() if incident.status == "queued"]
        for incident in sorted(queued, key=lambda item: item.first_seen):
            self.enqueue(incident.id)
        while True:
            incident_id = await self._queue.get()
            try:
                await self._process(incident_id)
            except Exception as error:
                logger.error("worker failed on %s (%s)", incident_id, type(error).__name__)

    async def _process(self, incident_id: str) -> None:
        incident = self._store.get(incident_id)
        if incident is None or incident.status != "queued":
            return
        report: Report | None = None
        failure: str | None = None
        try:
            incident.status = "analyzing"
            incident.steps = []
            incident.report = None
            incident.error = None
            self._store.update(incident)
            self._publish_updated(incident)
            report = await self._analyse(incident)
        except AnalysisError as error:
            failure = str(error)
        except Exception as error:
            logger.error("analysis of %s failed (%s)", incident_id, type(error).__name__)
            failure = f"analysis failed: internal error ({type(error).__name__})"

        if report is not None:
            incident.status = "done"
            incident.report = report
            event = (
                "analysis.completed",
                {"incident_id": incident.id, "report": report.model_dump(mode="json")},
            )
        else:
            incident.status = "failed"
            incident.error = failure
            event = ("analysis.failed", {"incident_id": incident.id, "error": failure})
        self._store.update(incident)
        self._bus.publish(*event)
        self._publish_updated(incident)
        if report is not None:
            self._maybe_call(incident)

    def _maybe_call(self, incident: Incident) -> None:
        """A failed call must not change the report the worker just stored."""
        try:
            place_call(incident, self._settings, self._bus)
        except Exception:
            logger.warning("voice call failed for %s", incident.id)

    async def _analyse(self, incident: Incident) -> Report:
        if self._settings.llm_backend == "grok_cli":
            from sherlog.agent.grok_backend import run_grok_analysis

            return await run_grok_analysis(
                incident,
                settings=self._settings,
                on_step=lambda step: self._on_step(incident, step),
            )
        return await run_analysis(
            incident,
            settings=self._settings,
            client=self._client,
            on_step=lambda step: self._on_step(incident, step),
        )

    def _on_step(self, incident: Incident, step: Step) -> None:
        """A step arrives twice (running, then ok or error). The second one replaces the first."""
        incident.steps = [*(earlier for earlier in incident.steps if earlier.index != step.index), step]
        self._store.update(incident)
        self._bus.publish("analysis.step", {"incident_id": incident.id, "step": step.model_dump(mode="json")})

    def _publish_updated(self, incident: Incident) -> None:
        summary = IncidentSummary.from_incident(incident)
        self._bus.publish("incident.updated", summary.model_dump(mode="json"))
