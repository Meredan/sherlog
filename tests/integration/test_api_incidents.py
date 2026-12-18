"""Gate 5: incident routes (contracts/http-api.md, FR-001, FR-010, FR-011)."""

import json
import re

import pytest

from tests.conftest import REPO, wait_for

pytestmark = [pytest.mark.p5]

SAMPLES = REPO / "samples" / "logs"
FAKE_LOGS = REPO / "tests" / "fixtures" / "logs"
LIMIT = 5 * 1024 * 1024
SUMMARY_KEYS = {
    "id",
    "title",
    "origin",
    "scenario_id",
    "status",
    "occurrences",
    "first_seen",
    "last_seen",
    "confidence",
}
INFO = "2026-11-15T10:00:00.000+01:00  INFO 1 --- [x] [main] t.Test : line {n}"
ERROR = "2026-11-15T10:00:01.000+01:00 ERROR 1 --- [x] [main] t.Test : something broke"


async def create_sample(client, scenario_id: str):
    return await client.post("/api/incidents", json={"source": "sample", "scenario_id": scenario_id})


async def create_paste(client, text: str):
    return await client.post("/api/incidents", json={"source": "paste", "text": text})


async def create_upload(client, content: bytes, name: str = "app.log"):
    return await client.post(
        "/api/incidents", data={"source": "upload"}, files={"file": (name, content, "text/plain")}
    )


def created_id(response) -> str:
    assert response.status_code == 201, response.text
    incident_id = response.json()["id"]
    assert re.fullmatch(r"inc_[0-9a-f]{8}", incident_id)
    return incident_id


async def detail(client, incident_id: str) -> dict:
    response = await client.get(f"/api/incidents/{incident_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def wait_status(client, incident_id: str, *wanted: str) -> dict:
    async def reached():
        incident = await detail(client, incident_id)
        return incident if incident["status"] in wanted else None

    return await wait_for(reached, timeout=15)


async def listing(client) -> list[dict]:
    response = await client.get("/api/incidents")
    assert response.status_code == 200, response.text
    return response.json()


def assert_error(response, status: int, detail_text: str | None = None) -> None:
    assert response.status_code == status, response.text
    message = response.json()["detail"]
    assert isinstance(message, str) and message
    if detail_text is not None:
        assert message == detail_text


async def test_empty_list(app_client):
    assert await listing(app_client) == []


async def test_sample_is_created_listed_and_analysed(app_client, settings_tmp):
    incident_id = created_id(await create_sample(app_client, "bad-config"))
    [summary] = await listing(app_client)
    assert set(summary) == SUMMARY_KEYS
    assert summary["id"] == incident_id

    incident = await wait_status(app_client, incident_id, "done", "failed")
    assert incident["status"] == "done", incident["error"]
    assert incident["origin"] == "sample"
    assert incident["scenario_id"] == "bad-config"
    assert incident["log_file"] == f"uploads/{incident_id}.log"
    assert incident["title"].startswith("ValueError")
    assert len(incident["title"]) <= 80
    assert incident["occurrences"] == 1
    assert incident["report"]["root_cause"]["file"] == "config/agents.toml"
    assert incident["report"]["evidence"]
    assert incident["report"]["fix"]["diff"].startswith("--- a/")
    assert incident["steps"] and all(step["status"] == "ok" for step in incident["steps"])
    stored = settings_tmp.data_dir / "uploads" / f"{incident_id}.log"
    assert stored.read_bytes() == (SAMPLES / "bad-config.log").read_bytes()

    [summary] = await listing(app_client)
    assert summary["status"] == "done"
    assert summary["confidence"] == "high"


async def test_paste_is_created_and_analysed(app_client):
    text = (SAMPLES / "missing-address.log").read_text(encoding="utf-8")
    incident_id = created_id(await create_paste(app_client, text))
    assert [item["id"] for item in await listing(app_client)] == [incident_id]
    incident = await wait_status(app_client, incident_id, "done", "failed")
    assert incident["status"] == "done", incident["error"]
    assert incident["origin"] == "paste"
    assert incident["scenario_id"] is None
    assert incident["report"]["root_cause"]["file"] == "tools/crm.py"


async def test_upload_is_created_and_analysed(app_client, settings_tmp):
    content = (SAMPLES / "missing-address.log").read_bytes()
    incident_id = created_id(await create_upload(app_client, content))
    assert [item["id"] for item in await listing(app_client)] == [incident_id]
    incident = await wait_status(app_client, incident_id, "done", "failed")
    assert incident["status"] == "done", incident["error"]
    assert incident["origin"] == "upload"
    assert incident["log_file"] == f"uploads/{incident_id}.log"
    assert (settings_tmp.data_dir / "uploads" / f"{incident_id}.log").read_bytes() == content
    assert incident["report"]["root_cause"]["file"] == "tools/crm.py"


async def test_client_file_name_does_not_decide_where_the_upload_is_stored(app_client, settings_tmp):
    incident_id = created_id(await create_upload(app_client, ERROR.encode(), name="../../escape.log"))
    assert (await detail(app_client, incident_id))["log_file"] == f"uploads/{incident_id}.log"
    uploads = settings_tmp.data_dir / "uploads"
    assert [path.name for path in uploads.iterdir()] == [f"{incident_id}.log"]
    assert not list(settings_tmp.data_dir.parent.rglob("escape.log"))


async def test_list_is_newest_first(app_client):
    first = created_id(await create_sample(app_client, "bad-config"))
    second = created_id(await create_sample(app_client, "missing-address"))
    assert [item["id"] for item in await listing(app_client)] == [second, first]


async def test_creating_publishes_incident_created(app_client):
    subscription = app_client.app.state.bus.subscribe()
    try:
        incident_id = created_id(await create_sample(app_client, "bad-config"))
        name, data = await subscription.get(5)
        while name == "status":
            name, data = await subscription.get(5)
        assert name == "incident.created"
        assert set(data) == SUMMARY_KEYS
        assert data["id"] == incident_id
    finally:
        subscription.close()


async def test_excerpt_is_first_error_with_30_lines_before_it(app_client):
    lines = [INFO.format(n=n) for n in range(1, 101)]
    lines += [ERROR] + [INFO.format(n=n) for n in range(102, 121)]
    incident_id = created_id(await create_paste(app_client, "\n".join(lines) + "\n"))
    incident = await detail(app_client, incident_id)
    assert (incident["excerpt_start_line"], incident["excerpt_end_line"]) == (71, 101)
    assert incident["excerpt"].rstrip("\n").split("\n") == lines[70:101]


async def test_log_without_error_gets_first_80_lines(app_client):
    lines = [INFO.format(n=n) for n in range(1, 201)]
    incident_id = created_id(await create_paste(app_client, "\n".join(lines) + "\n"))
    incident = await detail(app_client, incident_id)
    assert incident["title"] == "Log without errors"
    assert (incident["excerpt_start_line"], incident["excerpt_end_line"]) == (1, 80)
    assert incident["excerpt"].rstrip("\n").split("\n") == lines[:80]
    assert re.fullmatch(r"[0-9a-f]{40}", incident["fingerprint"])


@pytest.mark.parametrize("source", ["paste", "upload"])
async def test_more_than_5_mb_is_413(app_client, source):
    text = "a" * (LIMIT + 1)
    if source == "paste":
        response = await create_paste(app_client, text)
    else:
        response = await create_upload(app_client, text.encode())
    assert_error(response, 413, "log is larger than 5 MB")
    assert await listing(app_client) == []


async def test_exactly_5_mb_is_accepted(app_client):
    head = (ERROR + "\n").encode()
    filler = (INFO.format(n=1) + "\n").encode()
    content = head + filler * ((LIMIT - len(head)) // len(filler))
    content += b"x" * (LIMIT - len(content))
    assert len(content) == LIMIT
    created_id(await create_upload(app_client, content))


@pytest.mark.parametrize(
    "content",
    [b"\x89PNG\r\n\x1a\n\xff\xfe\xfd\x80\x81", b"looks like text\x00\x00but is binary\n"],
    ids=["invalid-utf8", "null-bytes"],
)
async def test_binary_file_is_415(app_client, content):
    assert_error(await create_upload(app_client, content), 415, "not a UTF-8 text file")
    assert await listing(app_client) == []


@pytest.mark.parametrize("text", ["", "  \n\t\n "], ids=["empty", "blank"])
async def test_empty_paste_is_422(app_client, text):
    assert_error(await create_paste(app_client, text), 422)
    assert await listing(app_client) == []


async def test_empty_upload_is_422(app_client):
    assert_error(await create_upload(app_client, b""), 422)
    assert await listing(app_client) == []


async def test_unknown_scenario_is_404(app_client):
    assert_error(await create_sample(app_client, "no-such-scenario"), 404)
    assert await listing(app_client) == []


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/api/incidents/inc_00000000"),
        ("POST", "/api/incidents/inc_00000000/analyze"),
        ("GET", "/api/incidents/inc_00000000/patch"),
    ],
)
async def test_unknown_id_is_404(app_client, method, path):
    assert_error(await app_client.request(method, path), 404)


async def test_analyze_again_is_202_and_runs_again(app_client, fake_llm):
    incident_id = created_id(await create_sample(app_client, "bad-config"))
    first = await wait_status(app_client, incident_id, "done", "failed")
    calls = len(fake_llm.requests())

    response = await app_client.post(f"/api/incidents/{incident_id}/analyze")
    assert response.status_code == 202, response.text
    assert response.json() == {"id": incident_id, "status": "queued"}

    async def ran_again():
        incident = await detail(app_client, incident_id)
        done = incident["status"] == "done" and len(fake_llm.requests()) == 2 * calls
        return incident if done else None

    again = await wait_for(ran_again, timeout=15)
    assert [step["tool"] for step in again["steps"]] == [step["tool"] for step in first["steps"]]
    assert len(await listing(app_client)) == 1


async def test_analyze_after_a_failed_run_is_202(app_client):
    text = (FAKE_LOGS / "fake-error401.log").read_text(encoding="utf-8")
    incident_id = created_id(await create_paste(app_client, text))
    incident = await wait_status(app_client, incident_id, "done", "failed")
    assert incident["status"] == "failed"
    assert "API key" in incident["error"]
    response = await app_client.post(f"/api/incidents/{incident_id}/analyze")
    assert response.status_code == 202, response.text


async def test_analyze_while_queued_or_analyzing_is_409(app_client):
    slow = (FAKE_LOGS / "fake-slow.log").read_text(encoding="utf-8")
    running = created_id(await create_paste(app_client, slow))
    await wait_status(app_client, running, "analyzing")
    waiting = created_id(await create_paste(app_client, slow))
    assert (await detail(app_client, waiting))["status"] == "queued"

    assert_error(await app_client.post(f"/api/incidents/{running}/analyze"), 409)
    assert_error(await app_client.post(f"/api/incidents/{waiting}/analyze"), 409)


async def test_patch_is_a_diff_attachment(app_client):
    incident_id = created_id(await create_sample(app_client, "missing-address"))
    incident = await wait_status(app_client, incident_id, "done", "failed")

    response = await app_client.get(f"/api/incidents/{incident_id}/patch")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].replace(" ", "").lower() == "text/x-diff;charset=utf-8"
    name = f'attachment; filename="sherlog-{incident_id}.patch"'
    assert response.headers["content-disposition"] == name
    assert response.text.startswith("--- a/")
    assert response.text == incident["report"]["fix"]["diff"]


async def test_patch_without_diff_is_404(app_client):
    text = (SAMPLES / "healthy.log").read_text(encoding="utf-8")
    incident_id = created_id(await create_paste(app_client, text))
    incident = await wait_status(app_client, incident_id, "done", "failed")
    assert incident["report"]["no_failure_found"] is True
    assert_error(await app_client.get(f"/api/incidents/{incident_id}/patch"), 404)


async def test_patch_before_there_is_a_report_is_404(app_client):
    slow = (FAKE_LOGS / "fake-slow.log").read_text(encoding="utf-8")
    incident_id = created_id(await create_paste(app_client, slow))
    assert_error(await app_client.get(f"/api/incidents/{incident_id}/patch"), 404)


async def test_detail_is_json_of_the_full_incident(app_client):
    incident_id = created_id(await create_sample(app_client, "bad-config"))
    incident = await wait_status(app_client, incident_id, "done", "failed")
    expected = app_client.app.state.store.get(incident_id).model_dump(mode="json")
    assert incident == json.loads(json.dumps(expected))
