"""Gate 5: log text is never parsed as HTML (FR-008)."""

import pytest
from playwright.sync_api import Page, expect

from tests.conftest import REPO
from tests.e2e.conftest import open_page, submit_upload

pytestmark = [pytest.mark.p5, pytest.mark.e2e]

PAYLOAD = '<img src=x onerror="window.__xss=1">'
TIMEOUT = 15_000


def test_markup_in_the_log_stays_text(sherlog_server, page: Page):
    open_page(page, sherlog_server)
    submit_upload(page, REPO / "tests" / "fixtures" / "xss.log")
    incident = page.get_by_test_id("incident")
    expect(incident).to_have_attribute("data-status", "done", timeout=TIMEOUT)
    expect(page.get_by_test_id("report")).to_be_visible()

    for name in ("step", "evidence"):
        rows = page.get_by_test_id(name)
        expect(rows.first).to_be_visible()
        for row in rows.all():
            row.click()

    expect(incident).to_contain_text(PAYLOAD)
    expect(page.get_by_test_id("col-investigation")).to_contain_text(PAYLOAD)
    expect(page.get_by_test_id("col-report")).to_contain_text(PAYLOAD)
    for column in ("col-incidents", "col-investigation", "col-report"):
        expect(page.get_by_test_id(column).locator("img")).to_have_count(0)
    assert page.evaluate("() => typeof window.__xss") == "undefined"
