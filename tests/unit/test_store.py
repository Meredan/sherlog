"""Gate 3: Store (research.md R8, guides/phase-3.md)."""

import contextlib
import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from sherlog.models import Incident, Report, RootCause, Step, Turn
from sherlog.store import Store

pytestmark = [pytest.mark.p3]

T0 = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)


def _report() -> Report:
    return Report(
        summary="Connections leak.",
        symptom="Inventory lookup fails.",
        root_cause=RootCause(
            description="A connection is never returned.", category="code", file="agents/scraper.py"
        ),
        confidence="high",
        confidence_reason="The leak warning names scraper.py.",
        model="fake-sherlog",
        duration_ms=12,
        created_at=T0,
    )


def _incident(number: int, *, minutes: int = 0, **overrides) -> Incident:
    moment = T0 + timedelta(minutes=minutes)
    values = dict(
        id=f"inc_{number:08x}",
        title=f"Error {number}",
        origin="paste",
        fingerprint=f"fp-{number}",
        status="queued",
        log_file=f"uploads/inc_{number:08x}.log",
        excerpt="2026-12-18 10:00:00 ERROR boom",
        excerpt_start_line=1,
        excerpt_end_line=1,
        first_seen=moment,
        last_seen=moment,
    )
    return Incident(**(values | overrides))


def _fresh(data_dir) -> Store:
    store = Store(data_dir)
    store.load()
    return store


def test_empty_store(tmp_path):
    store = _fresh(tmp_path)
    assert store.list() == []
    assert store.get("inc_00000001") is None
    assert store.find_by_fingerprint("fp-1") is None
    assert store.latest_with_report() is None


def test_add_get_and_update(tmp_path):
    store = _fresh(tmp_path)
    incident = _incident(1)
    store.add(incident)
    assert store.get(incident.id) == incident
    changed = incident.model_copy(update={"occurrences": 5, "status": "done", "report": _report()})
    store.update(changed)
    assert store.get(incident.id).occurrences == 5
    assert store.get(incident.id).report.summary == "Connections leak."
    assert len(store.list()) == 1


def test_list_is_newest_first(tmp_path):
    store = _fresh(tmp_path)
    for number, minutes in ((1, 10), (2, 30), (3, 20)):
        store.add(_incident(number, minutes=minutes))
    assert [item.id for item in store.list()] == ["inc_00000002", "inc_00000003", "inc_00000001"]
    first = store.get("inc_00000001")
    store.update(first.model_copy(update={"last_seen": T0 + timedelta(minutes=40)}))
    assert store.list()[0].id == "inc_00000001"


def test_find_by_fingerprint_and_latest_report(tmp_path):
    store = _fresh(tmp_path)
    store.add(_incident(1, minutes=1, status="done", report=_report()))
    store.add(_incident(2, minutes=2, status="done", report=_report()))
    store.add(_incident(3, minutes=3))
    assert store.find_by_fingerprint("fp-2").id == "inc_00000002"
    assert store.find_by_fingerprint("missing") is None
    assert store.latest_with_report().id == "inc_00000002"


def test_a_new_store_loads_the_same_state(tmp_path):
    store = _fresh(tmp_path)
    full = _incident(
        1,
        status="done",
        report=_report(),
        steps=[
            Step(
                index=1,
                tool="search_logs",
                args_summary='pattern="TypeError"',
                result_summary="1 match",
                result_preview="line",
                status="ok",
                duration_ms=3,
            )
        ],
        conversation=[Turn(question="why?", answer="missing address", channel="text", at=T0)],
    )
    store.add(full)
    store.add(_incident(2, minutes=5))
    again = _fresh(tmp_path)
    assert again.list() == store.list()
    assert again.get(full.id) == full


def test_save_goes_through_os_replace(tmp_path, monkeypatch):
    calls = []
    real_replace = os.replace

    def spy(source, target, *args, **kwargs):
        calls.append((str(source), str(target)))
        real_replace(source, target, *args, **kwargs)

    monkeypatch.setattr(os, "replace", spy)
    store = _fresh(tmp_path)
    store.add(_incident(1))
    target = str(tmp_path / "incidents.json")
    sources = [source for source, destination in calls if destination == target]
    assert sources
    assert all(source.endswith(".tmp") for source in sources)
    assert json.loads((tmp_path / "incidents.json").read_text(encoding="utf-8"))


def test_a_failed_replace_leaves_the_previous_file(tmp_path, monkeypatch):
    store = _fresh(tmp_path)
    store.add(_incident(1))
    before = (tmp_path / "incidents.json").read_bytes()

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    with contextlib.suppress(OSError):
        store.add(_incident(2))
    assert (tmp_path / "incidents.json").read_bytes() == before


def test_missing_directory_is_created(tmp_path):
    store = _fresh(tmp_path / "not" / "yet")
    store.add(_incident(1))
    assert (tmp_path / "not" / "yet" / "incidents.json").is_file()


def test_analyzing_becomes_failed_on_load_and_queued_stays(tmp_path):
    store = _fresh(tmp_path)
    store.add(_incident(1, status="analyzing"))
    store.add(_incident(2, status="queued"))
    store.add(_incident(3, status="done", report=_report()))
    again = _fresh(tmp_path)
    interrupted = again.get("inc_00000001")
    assert interrupted.status == "failed"
    assert interrupted.error == "interrupted by restart"
    assert again.get("inc_00000002").status == "queued"
    assert again.get("inc_00000002").error is None
    assert again.get("inc_00000003").status == "done"
    saved = json.loads((tmp_path / "incidents.json").read_text(encoding="utf-8"))
    by_id = {item["id"]: item for item in saved}
    assert by_id["inc_00000001"]["status"] == "failed"
    assert by_id["inc_00000001"]["error"] == "interrupted by restart"


@pytest.mark.parametrize(
    "content", ['{"broken": ', "not json at all", "", "[1, 2]"], ids=["cut", "text", "empty", "shape"]
)
def test_a_corrupt_file_starts_empty_and_keeps_a_copy(tmp_path, content):
    (tmp_path / "incidents.json").write_text(content, encoding="utf-8")
    store = _fresh(tmp_path)
    assert store.list() == []
    assert (tmp_path / "incidents.json.corrupt").read_text(encoding="utf-8") == content
    store.add(_incident(1))
    assert _fresh(tmp_path).get("inc_00000001") is not None
