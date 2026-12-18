"""Gate 5: an incident and its report survive a restart (FR-023)."""

import contextlib

import httpx
import pytest

from sherlog.main import create_app
from tests.conftest import wait_for

pytestmark = [pytest.mark.p5]


@contextlib.asynccontextmanager
async def running_app(settings):
    """One app with its lifespan, closed the way a stopped Sherlog process is closed."""
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


async def test_incident_and_report_survive_a_restart(settings_tmp, fake_llm):
    async with running_app(settings_tmp) as client:
        response = await client.post("/api/incidents", json={"source": "sample", "scenario_id": "bad-config"})
        assert response.status_code == 201, response.text
        incident_id = response.json()["id"]

        async def done():
            incident = (await client.get(f"/api/incidents/{incident_id}")).json()
            return incident if incident["status"] == "done" else None

        before = await wait_for(done, timeout=15)
        listed = (await client.get("/api/incidents")).json()
        patch = (await client.get(f"/api/incidents/{incident_id}/patch")).text
    calls = len(fake_llm.requests())

    async with running_app(settings_tmp) as client:
        response = await client.get(f"/api/incidents/{incident_id}")
        assert response.status_code == 200, response.text
        assert response.json() == before
        assert response.json()["report"] is not None
        assert (await client.get("/api/incidents")).json() == listed
        response = await client.get(f"/api/incidents/{incident_id}/patch")
        assert response.status_code == 200
        assert response.text == patch
    assert len(fake_llm.requests()) == calls, "a finished incident must not be analysed again"
