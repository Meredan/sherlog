"""Gate 6: break-it replays a recorded log when the fleet is down."""

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import open_page

pytestmark = [pytest.mark.p6, pytest.mark.e2e]

BUTTONS = ("break-missing-address", "break-bad-config", "break-pool-exhaustion")
REPLAY = "Demo service is not running – replaying a recorded log instead."
TIMEOUT = 30_000


def test_three_buttons_replay_and_the_pool_report(sherlog_server, page: Page):
    open_page(page, sherlog_server)
    demo = page.get_by_test_id("pill-demo")
    expect(demo).to_have_attribute("data-state", "problem")
    expect(demo).to_have_text("Agent fleet")
    watch = page.get_by_test_id("pill-watch")
    expect(watch).to_have_attribute("data-state", "ok")
    expect(watch).to_contain_text("Watching")

    banner = page.get_by_test_id("banner")
    for index, testid in enumerate(BUTTONS, start=1):
        page.get_by_test_id(testid).click()
        if index == 1:
            expect(banner).to_have_text(REPLAY, timeout=TIMEOUT)
        done = page.locator('[data-testid="incident"][data-status="done"]')
        expect(done).to_have_count(index, timeout=TIMEOUT)

    origins = page.get_by_test_id("incident-origin")
    expect(origins).to_have_count(3)
    for index in range(3):
        expect(origins.nth(index)).to_have_text("replay")
    expect(page.get_by_test_id("report-root-cause")).to_contain_text("agents/scraper.py")
    expect(page.get_by_test_id("report")).to_contain_text("inventory")
