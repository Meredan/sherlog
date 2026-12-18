"""A log handed in by a person becomes a queued incident. The caller stores it, or not."""

import hashlib
from datetime import UTC, datetime

from sherlog.config import Settings
from sherlog.logparse import fingerprint, parse_file, split_lines, title_for
from sherlog.models import Incident, Origin, new_incident_id
from sherlog.redact import redact

EXCERPT_LEAD_LINES = 30
EXCERPT_MAX_LINES = 80


def create_incident(
    settings: Settings, content: bytes, *, origin: Origin, scenario_id: str | None = None
) -> Incident:
    """Write the log under ``DATA_DIR/uploads`` and describe it. Does not put it in the store.

    The file on disk stays unredacted. The tools redact when they read it. The title and the excerpt
    are redacted here.
    """
    incident_id = new_incident_id()
    log_file = f"uploads/{incident_id}.log"
    target = settings.uploads_dir / f"{incident_id}.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)

    events = parse_file(target, file=log_file, app_package=settings.app_package_hint)
    event = next((item for item in events if item.level in ("ERROR", "FATAL")), None)
    lines = split_lines(content.decode("utf-8-sig", errors="replace"))
    if event:
        start = max(1, event.start_line - EXCERPT_LEAD_LINES)
        end = min(event.end_line, start + EXCERPT_MAX_LINES - 1, len(lines) or 1)
    else:
        start, end = 1, max(1, min(len(lines), EXCERPT_MAX_LINES))
    excerpt = redact("\n".join(lines[start - 1 : end]))

    now = datetime.now(UTC)
    return Incident(
        id=incident_id,
        title=redact(title_for(event)) if event else "Log without errors",
        origin=origin,
        scenario_id=scenario_id,
        fingerprint=fingerprint(event) if event else hashlib.sha1(excerpt.encode("utf-8")).hexdigest(),
        status="queued",
        log_file=log_file,
        excerpt=excerpt,
        excerpt_start_line=start,
        excerpt_end_line=end,
        first_seen=now,
        last_seen=now,
    )
