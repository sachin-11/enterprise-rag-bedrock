import anyio.to_thread
import pytest
from fastapi.testclient import TestClient

from app.core import aws_clients
from app.core.config import settings
from app.main import app


@pytest.fixture
def seven_threads(monkeypatch):
    monkeypatch.setattr(settings, "worker_threads", 7)
    aws_clients.get_boto3_session.cache_clear()
    yield
    aws_clients.get_boto3_session.cache_clear()


def test_startup_applies_the_worker_thread_setting(seven_threads):
    async def limit() -> float:
        return anyio.to_thread.current_default_thread_limiter().total_tokens

    with TestClient(app) as client:
        assert client.portal.call(limit) == 7


def test_aws_clients_keep_a_connection_per_worker_thread(seven_threads):
    session = aws_clients.get_boto3_session()
    assert session.client("bedrock-agent-runtime", region_name="us-east-1").meta.config.max_pool_connections == 7
    assert session.resource("dynamodb", region_name="us-east-1").meta.client.meta.config.max_pool_connections == 7


def test_a_client_with_its_own_timeouts_keeps_them(seven_threads):
    config = aws_clients.get_bedrock_rerank_client.__wrapped__().meta.config
    assert (config.max_pool_connections, config.read_timeout) == (7, 3)
