import pytest

pytestmark = pytest.mark.p2


def test_customer_without_address_returns_500_and_logs_the_type_error(client):
    http, log_path = client
    ok = http.post("/tickets", json={"customer_id": 1})
    assert ok.status_code == 201

    failed = http.post("/tickets", json={"customer_id": 3})
    assert failed.status_code == 500

    text = log_path.read_text(encoding="utf-8")
    assert "ERROR [support-agent] Ticket T-" in text or "ERROR [support-agent] Ticket T-" in text.replace(
        "  ", " "
    )
    assert "Ticket T-" in text and "failed" in text
    assert "[support-agent]" in text
    assert "TypeError: 'NoneType' object is not subscriptable" in text
    assert "shipping_city" in text
    assert "crm.py" in text
    assert text.rstrip().endswith("TypeError: 'NoneType' object is not subscriptable")

    reset = http.post("/admin/reset")
    assert reset.status_code == 200
