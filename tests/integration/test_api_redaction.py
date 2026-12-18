"""Gate 5: a secret in the triggering line never leaves the API or the event bus."""

import json

import pytest

from tests.conftest import REPO, wait_for

pytestmark = [pytest.mark.p5]

SECRET = "hunter2"


def log_with_secret() -> str:
    """password=hunter2 on the triggering ERROR line and on the exception line (the title)."""
    lines = (REPO / "samples" / "logs" / "missing-address.log").read_text(encoding="utf-8").split("\n")
    error = next(number for number, line in enumerate(lines) if " ERROR " in line)
    lines[error] += f" password={SECRET}"
    exception = next(number for number, line in enumerate(lines) if line.startswith("TypeError:"))
    lines[exception] += f" password={SECRET}"
    return "\n".join(lines)


async def test_secret_is_nowhere_in_detail_list_or_events(app_client, settings_tmp, fake_llm):
    subscription = app_client.app.state.bus.subscribe()
    events: list[tuple[str, dict]] = []
    try:
        response = await app_client.post(
            "/api/incidents", json={"source": "paste", "text": log_with_secret()}
        )
        assert response.status_code == 201, response.text
        assert SECRET not in response.text
        incident_id = response.json()["id"]

        async def run_finished():
            while (item := await subscription.get(0.05)) is not None:
                events.append(item)
                name, data = item
                if name == "incident.updated" and data["status"] in ("done", "failed"):
                    return True
            return False

        await wait_for(run_finished, timeout=15)
    finally:
        subscription.close()

    detail = await app_client.get(f"/api/incidents/{incident_id}")
    listed = await app_client.get("/api/incidents")
    incident = detail.json()

    assert incident["status"] == "done", incident["error"]
    assert incident["title"].startswith("TypeError")
    assert "[REDACTED]" in incident["title"]
    assert "[REDACTED]" in incident["excerpt"]
    assert any("[REDACTED]" in step["result_preview"] for step in incident["steps"])
    assert incident["report"]["evidence"]
    names = {name for name, _data in events}
    assert {"incident.created", "incident.updated", "analysis.step", "analysis.completed"} <= names

    for key in ("title", "excerpt", "report", "steps"):
        assert SECRET not in json.dumps(incident[key]), key
    assert SECRET not in detail.text
    assert SECRET not in listed.text
    for name, data in events:
        assert SECRET not in json.dumps(data), name
    patch = await app_client.get(f"/api/incidents/{incident_id}/patch")
    assert SECRET not in patch.text
    assert SECRET not in json.dumps(fake_llm.requests())
    # The file on disk stays unredacted. The tools redact when they read it.
    assert SECRET in (settings_tmp.data_dir / "uploads" / f"{incident_id}.log").read_text(encoding="utf-8")
