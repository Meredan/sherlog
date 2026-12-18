"""Gate 5: a failed analysis can be started again (FR-022)."""

import pytest
from playwright.sync_api import Page, expect

from tests.conftest import REPO
from tests.e2e.conftest import open_page, submit_upload

pytestmark = [pytest.mark.p5, pytest.mark.e2e]

TIMEOUT = 15_000


def test_failed_analysis_can_be_started_again(gated_sherlog, llm_gate, page: Page):
    open_page(page, gated_sherlog)
    submit_upload(page, REPO / "tests" / "fixtures" / "logs" / "fake-error401.log")

    incident = page.get_by_test_id("incident")
    expect(incident).to_have_attribute("data-status", "failed", timeout=TIMEOUT)
    message = page.get_by_text("Analysis failed:").first
    expect(message).to_be_visible()
    expect(message).to_contain_text("API key")
    rerun = page.get_by_test_id("rerun").locator("visible=true").first
    expect(rerun).to_be_visible()

    llm_gate.hold()
    rerun.click()
    expect(incident).to_have_attribute("data-status", "analyzing", timeout=TIMEOUT)
    expect(page.get_by_text("Analysis failed:")).to_have_count(0)
    expect(incident).to_have_count(1)

    llm_gate.open()
    expect(incident).to_have_attribute("data-status", "failed", timeout=TIMEOUT)
    expect(page.get_by_text("Analysis failed:").first).to_be_visible()
