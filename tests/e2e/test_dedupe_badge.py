"""Gate 6: three quick clicks of one break-it button share one incident."""

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import open_page

pytestmark = [pytest.mark.p6, pytest.mark.e2e]

TIMEOUT = 20_000


def test_three_quick_clicks_show_one_badge(sherlog_server, page: Page):
    open_page(page, sherlog_server)
    button = page.get_by_test_id("break-missing-address")
    expect(button).to_be_visible()
    for _ in range(3):
        button.click()
    incident = page.get_by_test_id("incident")
    expect(incident).to_have_count(1, timeout=TIMEOUT)
    expect(incident).to_contain_text(re.compile(r"×(?:[3-9]|\d{2,})"), timeout=TIMEOUT)
