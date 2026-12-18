import pytest

pytestmark = pytest.mark.p2


def test_reset_frees_held_connections(client):
    http, _log_path = client
    for _ in range(3):
        assert http.post("/scrape", json={"pages": 1}).status_code == 200

    reset = http.post("/admin/reset")
    assert reset.status_code == 200
    assert reset.json() == {"released": 3}

    inventory = http.get("/inventory/A-100")
    assert inventory.status_code == 200
    assert inventory.json() == {"sku": "A-100", "stock": 12}

    again = http.post("/admin/reset")
    assert again.status_code == 200
    assert again.json() == {"released": 0}
    assert http.get("/health").json() == {"status": "UP"}
