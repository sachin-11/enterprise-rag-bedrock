"""Set before any test imports the app: settings are read once, at import."""

import os

# Not setdefault: a developer's .env must not send test runs to LangSmith.
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")
os.environ.setdefault("BEDROCK_KB_ID", "test-kb")
os.environ.setdefault("OPENSEARCH_ENDPOINT", "https://example.us-east-1.aoss.amazonaws.com")
os.environ.setdefault("COHERE_API_KEY", "test-cohere-key")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def no_spreadsheets(monkeypatch):
    """Chat looks for spreadsheets on every question. Tests that need some replace this."""
    monkeypatch.setattr("app.services.table_question_service.list_tenant_files", lambda tenant_id: [])


@pytest.fixture(autouse=True)
def admin_data(monkeypatch):
    """No test sees what another one cached, or looks the LangSmith project up."""
    from app.services import admin_cache, admin_service, run_history_service

    monkeypatch.setattr(admin_cache.settings, "semantic_cache_backend", "memory")
    monkeypatch.setattr(admin_cache.settings, "run_history_enabled", False)
    monkeypatch.setattr(admin_service, "_project_id", lambda: "project")
    monkeypatch.setattr(run_history_service, "_project_id", lambda: "project")
    admin_cache._memory.clear()
    admin_service._shared_runs.clear()
