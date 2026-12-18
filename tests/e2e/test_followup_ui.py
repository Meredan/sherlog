"""Gate 7: a typed follow-up stays under the report (FR-019)."""

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import open_page, submit_sample

pytestmark = [pytest.mark.p7, pytest.mark.e2e]

QUESTION = "Why was the pool exhausted?"
ANSWER = "The pool is exhausted because report connections are never closed."
TIMEOUT = 20_000


def test_ask_shows_the_turn_and_keeps_it_after_reload(sherlog_server, page: Page, page_errors):
    # Reloading aborts the open event stream. That is the navigation, not a failed request.
    page_errors.allow("NS_BINDING_ABORTED")
    open_page(page, sherlog_server)
    expect(page.get_by_test_id("ask-input")).to_be_hidden()

    submit_sample(page, "Missing address")
    expect(page.get_by_test_id("report")).to_be_visible(timeout=TIMEOUT)
    ask = page.get_by_test_id("ask-input")
    expect(ask).to_be_visible()
    expect(ask).to_be_enabled()
    ask.fill(QUESTION)
    page.get_by_test_id("ask-send").click()

    turn = page.get_by_test_id("turn")
    expect(turn).to_be_visible(timeout=TIMEOUT)
    expect(turn).to_contain_text("You")
    expect(turn).to_contain_text(QUESTION)
    expect(turn).to_contain_text("Sherlog")
    expect(turn).to_contain_text(ANSWER)
    report = page.get_by_test_id("report").bounding_box()
    box = turn.bounding_box()
    assert report is not None and box is not None
    assert box["y"] >= report["y"] + report["height"] - 1

    ask.fill("What should we change?")
    ask.press("Enter")
    expect(page.get_by_test_id("turn")).to_have_count(2, timeout=TIMEOUT)

    page.reload(wait_until="domcontentloaded")
    expect(page.get_by_test_id("pill-llm")).to_have_attribute("data-state", "ok", timeout=TIMEOUT)
    page.get_by_test_id("incident").click()
    restored = page.get_by_test_id("turn")
    expect(restored).to_have_count(2, timeout=TIMEOUT)
    expect(restored.first).to_contain_text(QUESTION)
    expect(restored.first).to_contain_text(ANSWER)
    expect(restored.last).to_contain_text("What should we change?")
    expect(restored.last).to_contain_text("Sherlog")
