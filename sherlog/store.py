"""Incidents in memory, written to ``DATA_DIR/incidents.json`` after every change."""

import json
import logging
import os
import threading
from pathlib import Path

from sherlog.models import Incident

logger = logging.getLogger(__name__)


class Store:
    def __init__(self, data_dir: Path):
        self._path = Path(data_dir) / "incidents.json"
        self._incidents: dict[str, Incident] = {}
        self._lock = threading.Lock()

    def load(self) -> None:
        with self._lock:
            self._incidents = {}
            if not self._path.exists():
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if not isinstance(raw, list):
                    raise ValueError("backup is not a list")
                incidents = [Incident.model_validate(item) for item in raw]
            except (OSError, UnicodeError, ValueError) as exc:
                corrupt = self._path.with_name(self._path.name + ".corrupt")
                os.replace(self._path, corrupt)
                logger.warning(
                    "incident backup unreadable (%s), moved to %s", type(exc).__name__, corrupt.name
                )
                return
            interrupted = False
            for incident in incidents:
                if incident.status == "analyzing":
                    incident.status = "failed"
                    incident.error = "interrupted by restart"
                    interrupted = True
                self._incidents[incident.id] = incident
            if interrupted:
                self._save()

    def add(self, incident: Incident) -> None:
        with self._lock:
            self._incidents[incident.id] = incident
            self._save()

    def get(self, incident_id: str) -> Incident | None:
        with self._lock:
            return self._incidents.get(incident_id)

    def list(self) -> list[Incident]:
        """Newest ``last_seen`` first."""
        with self._lock:
            return sorted(self._incidents.values(), key=lambda incident: incident.last_seen, reverse=True)

    def update(self, incident: Incident) -> None:
        with self._lock:
            self._incidents[incident.id] = incident
            self._save()

    def find_by_fingerprint(self, fp: str) -> Incident | None:
        return next((incident for incident in self.list() if incident.fingerprint == fp), None)

    def latest_with_report(self) -> Incident | None:
        return next((incident for incident in self.list() if incident.report is not None), None)

    def _save(self) -> None:
        """Caller holds the lock. A crash leaves the previous file in place."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_name(self._path.name + ".tmp")
        payload = [incident.model_dump(mode="json") for incident in self._incidents.values()]
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, self._path)
