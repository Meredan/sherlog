"""Gate 5: without an LLM key the page says what is missing (FR-022)."""

import pytest
from playwright.sync_api import Page, expect

pytestmark = [pytest.mark.p5, pytest.mark.e2e]


def test_banner_and_red_pill_without_api_key(start_sherlog, page: Page):
    server = start_sherlog(LLM_API_KEY="")
    page.goto(server.base_url + "/", wait_until="domcontentloaded")
    banner = page.get_by_test_id("banner")
    expect(banner).to_be_visible(timeout=10_000)
    expect(banner).to_have_text("LLM is not configured. Set LLM_API_KEY and LLM_MODEL in .env and restart.")
    expect(page.get_by_test_id("pill-llm")).to_have_attribute("data-state", "problem")
