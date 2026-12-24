import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import health
from app.main import app


def test_railway_health_check_path_answers_without_login(monkeypatch):
    monkeypatch.setattr(health, "VERSION", "abc123")
    config = json.loads((Path(__file__).resolve().parents[1] / "railway.json").read_text(encoding="utf-8"))

    response = TestClient(app).get(config["deploy"]["healthcheckPath"])

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "abc123"}
