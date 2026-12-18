import pytest

pytestmark = pytest.mark.p2


def test_deep_research_returns_500_and_logs_the_value_error(client):
    http, log_path = client
    quick = http.post("/research", json={"topic": "pool sizing", "mode": "quick"})
    assert quick.status_code == 200

    failed = http.post("/research", json={"topic": "x", "mode": "deep"})
    assert failed.status_code == 500

    text = log_path.read_text(encoding="utf-8")
    assert "[research-agent]" in text
    assert "Research task failed" in text
    assert "ValueError: could not convert string to float: '0,7'" in text
    assert "research.py" in text
    assert text.rstrip().endswith("ValueError: could not convert string to float: '0,7'")

    reset = http.post("/admin/reset")
    assert reset.status_code == 200
