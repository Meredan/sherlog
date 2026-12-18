import re
import time

import pytest

pytestmark = pytest.mark.p2

LEAK = "Connection leak detection triggered"
TIMEOUT = "fleet.db.PoolTimeoutError: connection pool exhausted (3/3 in use, waited 2.0s)"


def _wait_for_leaks(path, count: int = 3, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    text = ""
    while time.monotonic() < deadline:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        if text.count(LEAK) >= count:
            return text
        time.sleep(0.05)
    raise AssertionError(f"expected {count} leak warnings, log was:\n{text}")


def test_three_scrapes_then_inventory_times_out(client):
    http, log_path = client
    for _ in range(3):
        response = http.post("/scrape", json={"pages": 3})
        assert response.status_code == 200
        assert response.json() == {"saved": 3}

    text = _wait_for_leaks(log_path)
    assert text.count(LEAK) == 3
    assert "Stack (most recent call last):" in text
    assert "save_results" in text
    assert "scraper.py" in text
    header = next(line for line in text.splitlines() if LEAK in line)
    assert re.fullmatch(
        r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} WARN  "
        r"\[fleet\.db\] Connection leak detection triggered for conn-\d+ "
        r"held by scraper-agent for 2\.0s",
        header,
    )

    started = time.monotonic()
    inventory = http.get("/inventory/A-100")
    waited = time.monotonic() - started
    assert inventory.status_code == 500
    assert 1.8 <= waited < 10
    text = log_path.read_text(encoding="utf-8")
    assert "ERROR [support-agent] Inventory lookup failed" in text or (
        "[support-agent]" in text and "Inventory lookup failed" in text
    )
    assert TIMEOUT in text
    assert "inventory.py" in text
    warn_at = text.find(LEAK)
    error_at = text.find("Inventory lookup failed")
    assert 0 <= warn_at < error_at

    reset = http.post("/admin/reset")
    assert reset.status_code == 200
    assert reset.json()["released"] == 3
    again = http.get("/inventory/A-100")
    assert again.status_code == 200
    assert again.json()["stock"] == 12
