"""Tell the page that a call is waiting (FR-030, PIVOT.md).

There is no webhook and no phone call. ``browser`` publishes ``call.incoming`` at most once per
incident and at most once per ``MAZED_CALL_COOLDOWN_S``. ``off`` (and any leftover mode) publishes
nothing. The worker calls ``place_call`` after an incident reaches ``done``.
"""

import time

from sherlog.agent.followup import spoken_summary
from sherlog.config import Settings
from sherlog.events import EventBus
from sherlog.models import Incident

_sent: set[str] = set()
_last: float | None = None


def reset_calls() -> None:
    """Forget which incidents already rang. Tests call this so one run does not block the next."""
    global _last
    _sent.clear()
    _last = None


def place_call(incident: Incident, settings: Settings, bus: EventBus, *, now: float | None = None) -> bool:
    """Publish ``call.incoming`` for a finished watch or replay incident. True when an event went out."""
    global _last
    if settings.mazed_call_mode != "browser":
        return False
    if incident.origin not in ("watch", "replay"):
        return False
    if incident.status != "done" or incident.report is None:
        return False
    if incident.id in _sent:
        return False
    moment = time.monotonic() if now is None else now
    if _last is not None and moment - _last < settings.mazed_call_cooldown_s:
        return False
    bus.publish(
        "call.incoming",
        {
            "incident_id": incident.id,
            "title": incident.title,
            "spoken_summary": spoken_summary(incident.report),
        },
    )
    _sent.add(incident.id)
    _last = moment
    return True
