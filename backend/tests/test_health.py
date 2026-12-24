from fastapi.testclient import TestClient

from app.api import health
from app.main import app


def test_health_answers_without_login_and_reports_the_commit(monkeypatch):
    monkeypatch.setattr(health, "VERSION", "abc123")

    response = TestClient(app).get("/health")  # the path set as the health check in Railway

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "abc123"}
