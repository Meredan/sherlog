"""Gate 7: incoming-call banner, without LiveKit and without the network (FR-030)."""

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import open_page

pytestmark = [pytest.mark.p7, pytest.mark.e2e]

TIMEOUT = 30_000
CALL = "Incoming call from Sherlog"
SUMMARY = "customer has no address"

STUB_SPEECH = """
window.__spoken = [];
function __sherlogSpeak(utterance) {
  const text = utterance && utterance.text ? String(utterance.text) : "";
  window.__spoken.push(text);
}
try {
  if (window.speechSynthesis) window.speechSynthesis.speak = __sherlogSpeak;
} catch (error) {}
try {
  Object.defineProperty(window, "speechSynthesis", {
    configurable: true,
    value: {
      speak: __sherlogSpeak,
      cancel() {},
      pause() {},
      resume() {},
      getVoices() { return []; },
      speaking: false,
      pending: false,
      paused: false,
      addEventListener() {},
      removeEventListener() {},
    },
  });
} catch (error) {}
"""


def _ring(page: Page):
    page.get_by_test_id("break-missing-address").click()
    banner = page.get_by_test_id("call-banner")
    expect(banner).to_be_visible(timeout=TIMEOUT)
    expect(banner).to_contain_text(CALL)
    expect(page.get_by_test_id("call-accept")).to_be_visible()
    expect(page.get_by_test_id("call-decline")).to_be_visible()
    expect(page.get_by_test_id("pill-voice")).to_be_visible()
    expect(page.get_by_test_id("pill-voice")).to_have_text("Voice")
    return banner


def test_decline_closes_the_incoming_call(sherlog_server, page: Page):
    urls: list[str] = []
    page.on("request", lambda request: urls.append(request.url))
    open_page(page, sherlog_server)
    banner = _ring(page)
    page.get_by_test_id("call-decline").click()
    expect(banner).to_be_hidden()
    expect(page.get_by_test_id("pill-voice")).to_have_text("Voice")
    assert not any("jsdelivr.net" in url or "/api/voice/token" in url for url in urls)


def test_accept_without_livekit_reads_the_summary(sherlog_server, page: Page, page_errors):
    page_errors.allow("/api/voice/token")
    page.add_init_script(STUB_SPEECH)
    urls: list[str] = []
    page.on("request", lambda request: urls.append(request.url))
    open_page(page, sherlog_server)
    _ring(page)
    page.get_by_test_id("call-accept").click()
    expect(page.get_by_test_id("call-banner")).to_be_hidden()
    expect(page.get_by_test_id("call-live")).to_be_hidden()
    page.wait_for_function("() => window.__spoken && window.__spoken.length > 0", timeout=TIMEOUT)
    spoken = page.evaluate("() => window.__spoken.slice()")
    assert any(SUMMARY in text for text in spoken)
    expect(page.get_by_test_id("pill-voice")).to_be_visible()
    expect(page.get_by_test_id("pill-voice")).to_have_text("Voice")
    assert not any("jsdelivr.net" in url for url in urls)
    assert page_errors.unexpected() == []
