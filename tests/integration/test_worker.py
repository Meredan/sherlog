"""Gate 4: one analysis at a time, status changes, and restart recovery."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from openai import AsyncOpenAI

from sherlog.events import EventBus
from sherlog.models import Step
from sherlog.store import Store
from tests.conftest import wait_for
from tests.integration.test_loop_scenarios import SEQUENCES, make_incident

pytestmark = [pytest.mark.p4]

REPO = Path(__file__).resolve().parents[2]
LOGS = REPO / "tests" / "fixtures" / "logs"
SAMPLES = REPO / "samples" / "logs"
KEY = "sk-sherlog-test-secret"
EARLY = datetime(2026, 1, 1, tzinfo=UTC)


def _client(settings) -> AsyncOpenAI:
    return AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key or "missing",
        timeout=30,
        max_retries=0,
    )


async def _events_after(worker, store, done_ids: list[str]):
    task = asyncio.create_task(worker.run_forever())
    try:
        await wait_for(
            lambda: all(store.get(incident_id).status in ("done", "failed") for incident_id in done_ids),
            timeout=20,
        )
        assert not task.done()
        events = []
        while True:
            item = await worker_sub_get(worker)
            if item is None:
                return events
            events.append(item)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def worker_sub_get(worker):
    return await worker._test_sub.get(0.05)


def _start(settings, store):
    from sherlog.worker import Worker

    bus = EventBus()
    worker = Worker(settings, store, bus, _client(settings))
    worker._test_sub = bus.subscribe()
    return worker


def _updated(events, incident_id):
    return [data for name, data in events if name == "incident.updated" and data["id"] == incident_id]


def _steps(events, incident_id):
    return [data for name, data in events if name == "analysis.step" and data["incident_id"] == incident_id]


async def test_two_incidents_run_one_after_another(settings_tmp):
    store = Store(settings_tmp.data_dir)
    store.load()
    pool = make_incident(
        settings_tmp,
        SAMPLES / "pool-exhaustion.log",
        scenario_id="pool-exhaustion",
        first_seen=EARLY,
        last_seen=EARLY,
    )
    missing = make_incident(
        settings_tmp,
        SAMPLES / "missing-address.log",
        scenario_id="missing-address",
        first_seen=EARLY + timedelta(seconds=1),
        last_seen=EARLY + timedelta(seconds=1),
    )
    store.add(pool)
    store.add(missing)
    assert store.get(pool.id).status == "queued"

    worker = _start(settings_tmp, store)
    events = await _events_after(worker, store, [pool.id, missing.id])

    active: set[str] = set()
    for name, data in events:
        if name != "incident.updated":
            continue
        assert "incident_id" not in data
        if data["status"] == "analyzing":
            active.add(data["id"])
        elif data["status"] in ("done", "failed"):
            active.discard(data["id"])
        assert len(active) <= 1

    pool_steps = _steps(events, pool.id)
    assert [item["step"]["tool"] for item in pool_steps] == [
        tool for tool in SEQUENCES["pool-exhaustion"] for _ in range(2)
    ]
    assert [item["step"]["status"] for item in pool_steps] == ["running", "ok"] * 4
    assert len(_steps(events, missing.id)) == 2 * len(SEQUENCES["missing-address"])

    names = []
    for name, data in events:
        if name == "analysis.step":
            names.append(("step", data["incident_id"]))
        elif name in ("analysis.completed", "analysis.failed"):
            names.append((name, data["incident_id"]))
    pool_done = names.index(("analysis.completed", pool.id))
    missing_first = names.index(("step", missing.id))
    assert pool_done < missing_first

    pool_updates = _updated(events, pool.id)
    assert [item["status"] for item in pool_updates] == ["analyzing", "done"]
    assert pool_updates[0]["confidence"] is None
    assert pool_updates[-1]["confidence"] == "high"
    completed = [
        data for name, data in events if name == "analysis.completed" and data["incident_id"] == pool.id
    ]
    assert completed[0]["report"]["root_cause"]["file"] == "agents/scraper.py"
    assert store.get(pool.id).status == "done"
    assert store.get(missing.id).status == "done"


async def test_llm_failure_marks_the_incident_and_the_worker_continues(settings_tmp):
    settings = settings_tmp.model_copy(update={"llm_api_key": KEY})
    store = Store(settings.data_dir)
    store.load()
    broken = make_incident(settings, LOGS / "fake-error401.log", first_seen=EARLY, last_seen=EARLY)
    healthy = make_incident(
        settings,
        REPO / "samples" / "logs" / "healthy.log",
        first_seen=EARLY + timedelta(seconds=1),
        last_seen=EARLY + timedelta(seconds=1),
    )
    store.add(broken)
    store.add(healthy)
    worker = _start(settings, store)
    events = await _events_after(worker, store, [broken.id, healthy.id])

    failed = store.get(broken.id)
    assert failed.status == "failed"
    assert failed.error == "LLM rejected the API key"
    assert KEY not in failed.error
    assert "Traceback" not in (failed.error or "")
    assert store.get(healthy.id).status == "done"
    [failure] = [
        data for name, data in events if name == "analysis.failed" and data["incident_id"] == broken.id
    ]
    assert failure["error"] == "LLM rejected the API key"
    assert _updated(events, broken.id)[-1]["status"] == "failed"


async def test_rerun_clears_steps_report_and_error(settings_tmp):
    store = Store(settings_tmp.data_dir)
    store.load()
    incident = make_incident(settings_tmp, REPO / "samples" / "logs" / "healthy.log")
    store.add(incident)
    worker = _start(settings_tmp, store)
    task = asyncio.create_task(worker.run_forever())
    try:
        await wait_for(lambda: store.get(incident.id).status == "done", timeout=20)
        finished = store.get(incident.id)
        finished.status = "queued"
        finished.steps = [
            Step(
                index=99,
                tool="old_step",
                args_summary="old",
                result_summary="old",
                result_preview="old",
                status="ok",
            )
        ]
        finished.error = "previous"
        store.update(finished)
        worker.enqueue(incident.id)
        await wait_for(
            lambda: (
                store.get(incident.id).status == "done"
                and all(step.tool != "old_step" for step in store.get(incident.id).steps)
                and store.get(incident.id).error is None
            ),
            timeout=20,
        )
        again = store.get(incident.id)
        assert again.report is not None
        assert again.report.no_failure_found is True
        assert [step.tool for step in again.steps] == ["list_log_files"]
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.parametrize("origin", ["watch", "replay"])
async def test_watch_and_replay_see_every_log_file(settings_tmp, fake_llm, origin):
    healthy = (REPO / "samples" / "logs" / "healthy.log").read_text(encoding="utf-8")
    (settings_tmp.log_dir / "alpha.log").write_text(healthy, encoding="utf-8")
    (settings_tmp.log_dir / "beta.log").write_text("beta is fine\n", encoding="utf-8")
    incident = make_incident(
        settings_tmp, REPO / "samples" / "logs" / "healthy.log", origin=origin, log_file="alpha.log"
    )
    store = Store(settings_tmp.data_dir)
    store.load()
    store.add(incident)
    worker = _start(settings_tmp, store)
    task = asyncio.create_task(worker.run_forever())
    try:
        await wait_for(lambda: store.get(incident.id).status == "done", timeout=20)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    listing = next(
        message["content"]
        for body in fake_llm.requests()
        for message in body["messages"]
        if message.get("role") == "tool"
    )
    assert "alpha.log" in listing
    assert "beta.log" in listing


async def test_app_start_fails_interrupted_work_and_runs_the_queue(settings_tmp):
    from sherlog.main import create_app

    store = Store(settings_tmp.data_dir)
    store.load()
    interrupted = make_incident(
        settings_tmp,
        REPO / "samples" / "logs" / "healthy.log",
        status="analyzing",
        first_seen=EARLY,
        last_seen=EARLY,
    )
    queued = make_incident(
        settings_tmp,
        REPO / "samples" / "logs" / "healthy.log",
        first_seen=EARLY + timedelta(seconds=1),
        last_seen=EARLY + timedelta(seconds=1),
    )
    store.add(interrupted)
    store.add(queued)

    app = create_app(settings_tmp)
    async with app.router.lifespan_context(app):
        await wait_for(lambda: app.state.store.get(queued.id).status == "done", timeout=20)
        failed = app.state.store.get(interrupted.id)
        assert failed.status == "failed"
        assert failed.error == "interrupted by restart"
        assert failed.report is None
        assert app.state.store.get(queued.id).report is not None
