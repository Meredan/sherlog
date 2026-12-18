import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.p2


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_LOG_FILE", str(tmp_path / "fleet.log"))
    monkeypatch.setenv("FLEET_BACKGROUND", "0")
    from fleet.app import app

    with TestClient(app) as http:
        yield http, tmp_path / "fleet.log"
