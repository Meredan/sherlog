"""Gate 6: a line appended to the watched file becomes a finished report."""

import time

import pytest

from tests.conftest import REPO, wait_for

pytestmark = [pytest.mark.p6]


async def test_appending_a_sample_log_is_analysed(make_client, settings_tmp):
    client = await make_client(watch_file="fleet.log")
    await wait_for(lambda: client.app.state.watcher._started)
    subscription = client.app.state.bus.subscribe()
    sample = (REPO / "samples" / "logs" / "missing-address.log").read_bytes()
    if not sample.endswith(b"\n"):
        sample += b"\n"
    (settings_tmp.log_dir / "fleet.log").write_bytes(sample)

    created = None
    completed = None
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and completed is None:
        item = await subscription.get(0.5)
        if item is None:
            continue
        name, data = item
        if name == "incident.created":
            created = data
        elif name == "analysis.completed" and created and data["incident_id"] == created["id"]:
            completed = data
    assert created is not None, "no incident.created"
    assert created["origin"] == "watch"
    assert created["scenario_id"] is None
    assert completed is not None, "no analysis.completed"
    assert "TypeError" in completed["report"]["summary"] or completed["report"]["root_cause"]["file"]
