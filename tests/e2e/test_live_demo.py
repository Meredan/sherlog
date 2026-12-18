"""Gate 6: break-it against a real agent fleet (marker java_live)."""

import os
import subprocess
import sys

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.conftest import REPO, free_port
from tests.e2e.conftest import _wait_http, open_page

pytestmark = [pytest.mark.p6, pytest.mark.e2e, pytest.mark.java_live]

BUTTONS = ("break-missing-address", "break-bad-config", "break-pool-exhaustion")
TIMEOUT = 60_000


def _trigger_url(response, scenario_id: str) -> bool:
    return response.request.method == "POST" and response.url.endswith(f"/api/demo/trigger/{scenario_id}")


def test_three_live_triggers_then_reset(start_sherlog, page: Page, tmp_path):
    port = free_port()
    log_dir = tmp_path / "logs"
    log_dir.mkdir(exist_ok=True)
    out = tmp_path / "fleet.out"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", str(tmp_path)),
        "FLEET_PORT": str(port),
        "FLEET_LOG_FILE": str(log_dir / "fleet.log"),
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "fleet"],
        cwd=REPO,
        env=env,
        stdout=out.open("w"),
        stderr=subprocess.STDOUT,
    )
    try:
        _wait_http(f"http://127.0.0.1:{port}/health", proc, out)
        server = start_sherlog(DEMO_SERVICE_URL=f"http://127.0.0.1:{port}")
        open_page(page, server)
        for testid in BUTTONS:
            scenario_id = testid.removeprefix("break-")
            with page.expect_response(
                lambda response, scenario_id=scenario_id: _trigger_url(response, scenario_id), timeout=TIMEOUT
            ) as caught:
                page.get_by_test_id(testid).click()
            payload = caught.value.json()
            assert payload["mode"] == "live", payload

        incidents = page.get_by_test_id("incident")
        expect(incidents).to_have_count(3, timeout=TIMEOUT)
        expect(page.locator('[data-testid="incident"][data-status="done"]')).to_have_count(3, timeout=TIMEOUT)
        for index in range(3):
            incidents.nth(index).click()
            expect(page.get_by_test_id("report")).to_be_visible(timeout=TIMEOUT)

        with page.expect_response(
            lambda response: response.request.method == "POST" and response.url.endswith("/api/demo/reset"),
            timeout=TIMEOUT,
        ) as caught:
            page.get_by_test_id("reset").click()
        assert caught.value.json()["ok"] is True
        inventory = httpx.get(f"http://127.0.0.1:{port}/inventory/A-100", timeout=10)
        assert inventory.status_code == 200
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
