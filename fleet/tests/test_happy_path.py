import pytest

pytestmark = pytest.mark.p2


def test_healthy_requests_return_seed_data(client):
    http, log_path = client
    assert http.app.state.tasks == []

    ada = http.post("/tickets", json={"customer_id": 1})
    assert ada.status_code == 201
    assert ada.json()["city"] == "Vienna"
    assert ada.json()["ticket"].startswith("T-")

    linus = http.post("/tickets", json={"customer_id": 2})
    assert linus.status_code == 201
    assert linus.json()["city"] == "Graz"

    quick = http.post("/research", json={"topic": "pool sizing", "mode": "quick"})
    assert quick.status_code == 200
    assert "answer" in quick.json()

    sku = http.get("/inventory/A-100")
    assert sku.status_code == 200
    assert sku.json() == {"sku": "A-100", "stock": 12}

    empty = http.get("/inventory/B-200")
    assert empty.status_code == 200
    assert empty.json() == {"sku": "B-200", "stock": 0}

    health = http.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "UP"}

    text = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    assert "ERROR" not in text


def test_one_scrape_saves_pages_and_leaves_inventory_available(client):
    http, _log_path = client
    saved = http.post("/scrape", json={"pages": 3})
    assert saved.status_code == 200
    assert saved.json() == {"saved": 3}
    assert http.get("/inventory/A-100").status_code == 200
    reset = http.post("/admin/reset")
    assert reset.status_code == 200
    assert reset.json()["released"] == 1
