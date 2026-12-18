"""Gate 5: the page loads, three columns, empty copy, layout (design.md)."""

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import open_page

pytestmark = [pytest.mark.p5, pytest.mark.e2e]

COLUMNS = ("col-incidents", "col-investigation", "col-report")
EMPTY_TEXTS = {
    "col-incidents": "No incidents yet. Break something or start a new analysis.",
    "col-investigation": "Pick an incident to see how Sherlog investigates.",
    "col-report": "The report appears here when the investigation is done.",
}


def boxes(page: Page) -> list[dict]:
    return [page.get_by_test_id(column).bounding_box() for column in COLUMNS]


def overflow(page: Page) -> dict:
    return page.evaluate(
        """() => {
            const root = document.documentElement;
            return {x: root.scrollWidth - root.clientWidth, y: root.scrollHeight - root.clientHeight};
        }"""
    )


def test_page_loads_with_empty_columns(sherlog_server, page: Page):
    open_page(page, sherlog_server)
    expect(page.locator("h1")).to_contain_text("Sherlog")
    expect(page.locator(".tagline")).to_have_text("on-call for your AI agents")
    for column, text in EMPTY_TEXTS.items():
        expect(page.get_by_test_id(column)).to_be_visible()
        expect(page.get_by_test_id(column)).to_contain_text(text)
    expect(page.get_by_test_id("incident")).to_have_count(0)
    expect(page.get_by_test_id("pill-llm")).to_have_attribute("data-state", "ok")
    for name in ("pill-watch", "pill-demo", "pill-voice"):
        expect(page.get_by_test_id(name)).to_be_visible()
    expect(page.get_by_test_id("new-analysis")).to_be_visible()
    expect(page.get_by_test_id("analyze")).to_be_hidden()
    expect(page.get_by_test_id("banner")).to_be_hidden()


@pytest.mark.parametrize("width, height", [(1440, 900), (1100, 800)])
def test_wide_window_shows_three_columns_without_page_scroll(sherlog_server, page: Page, width, height):
    page.set_viewport_size({"width": width, "height": height})
    open_page(page, sherlog_server)
    incidents, investigation, report = boxes(page)
    assert incidents["y"] == pytest.approx(investigation["y"], abs=1)
    assert investigation["y"] == pytest.approx(report["y"], abs=1)
    assert incidents["x"] + incidents["width"] <= investigation["x"] + 1
    assert investigation["x"] + investigation["width"] <= report["x"] + 1
    assert incidents["width"] == pytest.approx(280, abs=2)
    assert report["width"] > investigation["width"]
    assert report["x"] + report["width"] <= width + 1
    assert overflow(page) == {"x": 0, "y": 0}


def test_narrow_window_stacks_the_columns(sherlog_server, page: Page):
    page.set_viewport_size({"width": 800, "height": 900})
    open_page(page, sherlog_server)
    incidents, investigation, report = boxes(page)
    assert incidents["x"] == pytest.approx(investigation["x"], abs=1)
    assert investigation["x"] == pytest.approx(report["x"], abs=1)
    assert incidents["y"] + incidents["height"] <= investigation["y"] + 1
    assert investigation["y"] + investigation["height"] <= report["y"] + 1
    assert overflow(page)["x"] == 0
