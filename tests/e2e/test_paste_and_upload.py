"""Gate 5: paste and upload, secrets stay out of the page, dialog error copy."""

import pytest
from playwright.sync_api import Page, expect

from tests.conftest import REPO
from tests.e2e.conftest import open_page, submit_paste, submit_upload

pytestmark = [pytest.mark.p5, pytest.mark.e2e]

SAMPLES = REPO / "samples" / "logs"
SECRET = "hunter2"
TIMEOUT = 15_000


def log_with_secret() -> str:
    text = (SAMPLES / "missing-address.log").read_text(encoding="utf-8")
    lines = text.split("\n")
    error = next(number for number, line in enumerate(lines) if " ERROR " in line)
    lines[error] += f" password={SECRET}"
    exception = next(number for number, line in enumerate(lines) if line.startswith("TypeError:"))
    lines[exception] += f" password={SECRET}"
    return "\n".join(lines)


def expect_done(page: Page, origin: str) -> None:
    incident = page.get_by_test_id("incident")
    expect(incident).to_have_count(1)
    expect(incident).to_have_attribute("data-status", "done", timeout=TIMEOUT)
    expect(incident.get_by_test_id("incident-origin")).to_have_text(origin)
    expect(page.get_by_test_id("report")).to_be_visible()


def test_pasted_secret_is_nowhere_in_the_dom(sherlog_server, page: Page):
    open_page(page, sherlog_server)
    submit_paste(page, log_with_secret())
    expect_done(page, "paste")
    expect(page.get_by_test_id("report-root-cause")).to_contain_text("tools/crm.py")
    expect(page.get_by_test_id("incident")).to_contain_text("[REDACTED]")

    for name in ("step", "evidence"):
        rows = page.get_by_test_id(name)
        expect(rows.first).to_be_visible()
        for row in rows.all():
            row.click()

    assert SECRET not in page.content()
    assert SECRET not in page.evaluate("() => document.body.textContent")


def test_uploaded_log_gets_a_report(sherlog_server, page: Page):
    open_page(page, sherlog_server)
    submit_upload(page, SAMPLES / "bad-config.log")
    expect(page.get_by_test_id("analyze")).to_be_hidden()
    expect_done(page, "upload")
    expect(page.get_by_test_id("report-root-cause")).to_contain_text("config/agents.toml")


def test_log_without_failure_says_so(sherlog_server, page: Page):
    open_page(page, sherlog_server)
    submit_upload(page, SAMPLES / "healthy.log")
    expect_done(page, "upload")
    expect(page.get_by_test_id("col-report")).to_contain_text("No failure found in this log.")


@pytest.mark.parametrize(
    "content, status, message",
    [
        (b"\x89PNG\r\n\x1a\n\x00\x00\xff\xfe\x80", 415, "That does not look like a text log."),
        (b"a" * (5 * 1024 * 1024 + 1), 413, "That file is larger than 5 MB."),
    ],
    ids=["binary", "too-large"],
)
def test_rejected_upload_shows_the_message_in_the_dialog(
    sherlog_server, page: Page, page_errors, content, status, message
):
    page_errors.allow(f"response: {status} {sherlog_server.base_url}/api/incidents")
    page_errors.allow(f"status of {status}")
    open_page(page, sherlog_server)
    page.get_by_test_id("new-analysis").click()
    expect(page.get_by_test_id("dialog-error")).to_be_hidden()
    page.get_by_test_id("tab-upload").click()
    page.get_by_test_id("upload-file").set_input_files(
        {"name": "app.log", "mimeType": "application/octet-stream", "buffer": content}
    )
    page.get_by_test_id("analyze").click()

    expect(page.get_by_test_id("dialog-error")).to_have_text(message, timeout=TIMEOUT)
    expect(page.get_by_test_id("analyze")).to_be_visible()
    expect(page.get_by_test_id("incident")).to_have_count(0)
