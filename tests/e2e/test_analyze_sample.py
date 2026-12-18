"""Gate 5: analyse a sample, watch the steps, read the report."""

import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.conftest import REPO
from tests.e2e.conftest import open_page, submit_sample

pytestmark = [pytest.mark.p5, pytest.mark.e2e]

QUOTE = 'return customer["address"]["city"]'
TOOLS = ["log_overview", "search_logs", "read_source", "submit_report"]
TIMEOUT = 15_000


def test_steps_appear_one_after_the_other(gated_sherlog, llm_gate, page: Page):
    open_page(page, gated_sherlog)
    llm_gate.hold()
    submit_sample(page, "Missing address")

    expect(page.get_by_test_id("analyze")).to_be_hidden()
    incident = page.get_by_test_id("incident")
    expect(incident).to_have_count(1)
    expect(incident).to_have_attribute("data-status", "analyzing", timeout=TIMEOUT)
    steps = page.get_by_test_id("step")
    expect(steps).to_have_count(0)

    for number, tool in enumerate(TOOLS[:3], start=1):
        llm_gate.release_one()
        expect(steps).to_have_count(number, timeout=TIMEOUT)
        expect(steps.nth(number - 1)).to_contain_text(tool)
        expect(steps.nth(number - 1)).to_have_attribute("data-status", "ok", timeout=TIMEOUT)
        expect(page.get_by_test_id("report")).to_have_count(0)
        expect(incident).to_have_attribute("data-status", "analyzing")

    llm_gate.open()
    expect(incident).to_have_attribute("data-status", "done", timeout=TIMEOUT)
    expect(page.get_by_test_id("report")).to_be_visible()


def test_second_incident_waits_with_queued_text(gated_sherlog, llm_gate, page: Page):
    open_page(page, gated_sherlog)
    llm_gate.hold()
    submit_sample(page, "Missing address")
    incidents = page.get_by_test_id("incident")
    expect(incidents).to_have_count(1)
    expect(incidents.first).to_have_attribute("data-status", "analyzing", timeout=TIMEOUT)

    submit_sample(page, "Bad config")
    expect(incidents).to_have_count(2)
    queued = page.locator('[data-testid="incident"][data-status="queued"]')
    expect(queued).to_have_count(1)
    expect(queued).to_contain_text("ValueError")
    expect(page.get_by_text("Queued…").first).to_be_visible()

    llm_gate.open()
    expect(page.locator('[data-testid="incident"][data-status="done"]')).to_have_count(2, timeout=TIMEOUT)
    expect(page.get_by_test_id("report-root-cause")).to_contain_text("config/agents.toml")


@pytest.mark.parametrize("viewport", [(1440, 900), (1100, 800)], ids=["1440", "1100"])
def test_report_shows_root_cause_evidence_and_diff(sherlog_server, page: Page, viewport):
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    open_page(page, sherlog_server)
    submit_sample(page, "Missing address")

    incident = page.get_by_test_id("incident")
    expect(incident).to_have_count(1)
    expect(incident).to_have_attribute("data-status", "done", timeout=TIMEOUT)
    expect(incident).to_have_attribute("data-id", re.compile(r"^inc_[0-9a-f]{8}$"))
    expect(incident).to_contain_text("TypeError")
    expect(incident.get_by_test_id("incident-origin")).to_have_text("sample")

    steps = page.get_by_test_id("step")
    expect(steps.nth(2)).to_be_visible()
    for number, tool in enumerate(TOOLS[:3]):
        expect(steps.nth(number)).to_contain_text(tool)

    expect(page.get_by_test_id("report-summary")).to_contain_text("address")
    expect(page.get_by_test_id("report-root-cause")).to_contain_text("tools/crm.py")
    expect(page.get_by_test_id("report-confidence")).to_contain_text(re.compile("high", re.IGNORECASE))
    expect(page.get_by_test_id("rerun")).to_be_visible()

    evidence = page.get_by_test_id("evidence").filter(has_text="The address is read without a check.")
    expect(evidence).to_have_count(1)
    expect(evidence).to_contain_text("tools/crm.py")
    quote = evidence.get_by_text(QUOTE).first
    expect(quote).to_be_hidden()
    evidence.click()
    expect(quote).to_be_visible()

    read_source = steps.nth(2)
    preview = read_source.get_by_text("def shipping_city").first
    expect(preview).to_be_hidden()
    read_source.click()
    expect(preview).to_be_visible()

    diff = page.get_by_test_id("diff")
    expect(diff).to_be_visible()
    added = diff.locator("div").filter(has_text=re.compile(r"^\+(?!\+\+)"))
    removed = diff.locator("div").filter(has_text=re.compile(r"^-(?!--)"))
    expect(added.last).to_be_visible()
    expect(removed.last).to_be_visible()
    expect(added.last).to_have_css("background-color", "rgba(63, 185, 80, 0.15)")
    expect(removed.last).to_have_css("background-color", "rgba(248, 81, 73, 0.15)")

    assert page.evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth")

    with page.expect_download() as info:
        page.get_by_test_id("download-patch").click()
    download = info.value
    assert re.fullmatch(r"sherlog-inc_[0-9a-f]{8}\.patch", download.suggested_filename)
    assert Path(download.path()).read_text(encoding="utf-8").startswith("--- a/")

    copy = page.get_by_test_id("copy-diff")
    label = copy.inner_text()
    copy.click()
    expect(copy).to_have_text("Copied")
    expect(copy).to_have_text(label, timeout=5_000)

    target = REPO / "test-results" / f"analyze_sample_{viewport[0]}.png"
    target.parent.mkdir(exist_ok=True)
    page.screenshot(path=target)
