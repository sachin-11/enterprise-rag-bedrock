"""Cached admin data: who sees it, when it is loaded again, and what happens while LangSmith is down."""

import os
import threading
import time

import pytest
from langsmith.utils import LangSmithConnectionError, LangSmithError
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from app.services import admin_cache, feedback_service


@pytest.fixture(params=["memory", "redis"])
def backend(request, monkeypatch):
    if request.param == "redis":
        if not os.getenv("TEST_REDIS_URL"):
            pytest.skip("needs an empty Redis in TEST_REDIS_URL")
        redis = Redis.from_url(os.environ["TEST_REDIS_URL"], decode_responses=True)
        redis.flushdb()
        monkeypatch.setattr(admin_cache, "get_redis_client", lambda: redis)
        monkeypatch.setattr(admin_cache.settings, "semantic_cache_backend", "redis")
    return request.param


class Source:
    """Returns 1, 2, 3... so that a test can tell which load it sees."""

    def __init__(self):
        self.loads = 0
        self.error = None

    def __call__(self):
        self.loads += 1
        if self.error:
            raise self.error
        return self.loads


def _get(source, tenant_id="tenant-a", name="stats", **params):
    return admin_cache.get(tenant_id, name, params, source, int)


def _settle():
    deadline = time.time() + 5
    while admin_cache._loading and time.time() < deadline:
        time.sleep(0.005)
    assert not admin_cache._loading


def _age(monkeypatch, seconds):
    now = time.time
    monkeypatch.setattr(admin_cache.time, "time", lambda: now() + seconds)


def test_a_result_is_loaded_once(backend):
    source = Source()
    assert [_get(source, days=7), _get(source, days=7)] == [1, 1]
    assert source.loads == 1


def test_organizations_endpoints_and_params_are_kept_apart(backend):
    source = Source()
    seen = [
        _get(source, days=7),
        _get(source, "tenant-b", days=7),
        _get(source, name="gaps", days=7),
        _get(source, days=30),
        _get(source, days=7, limit=5),
    ]
    assert seen == [1, 2, 3, 4, 5]


def test_an_old_result_is_returned_at_once_and_replaced(backend, monkeypatch):
    source = Source()
    _get(source)
    _age(monkeypatch, admin_cache.FRESH_SECONDS + 1)
    assert _get(source) == 1
    _settle()
    assert _get(source) == 2


def test_new_data_marks_only_that_organizations_results_as_old(backend):
    source, other = Source(), Source()
    _get(source)
    _get(other, "tenant-b")
    admin_cache.invalidate("tenant-a")
    _get(source)
    _settle()
    assert _get(source) == 2
    assert _get(other, "tenant-b") == 1


def test_data_that_changes_during_a_load_is_loaded_again(backend):
    source = Source()

    def load():
        admin_cache.invalidate("tenant-a")
        return source()

    assert _get(load) == 1
    assert _get(source) == 1
    _settle()
    assert _get(source) == 2


def test_the_last_result_is_kept_while_langsmith_is_down(backend):
    source = Source()
    _get(source)
    source.error = LangSmithConnectionError("down")
    admin_cache.invalidate("tenant-a")
    for _ in range(3):
        assert _get(source) == 1
        _settle()


def test_a_first_load_that_fails_is_reported_and_not_stored(backend):
    source = Source()
    source.error = LangSmithConnectionError("down")
    with pytest.raises(LangSmithError):
        _get(source)
    _settle()
    source.error = None
    assert _get(source) == 2


def test_a_first_load_that_hangs_gives_up_but_is_ready_later(monkeypatch):
    monkeypatch.setattr(admin_cache, "FIRST_LOAD_TIMEOUT_SECONDS", 0.05)
    release = threading.Event()

    def load():
        release.wait(5)
        return 1

    with pytest.raises(LangSmithError):  # which the app answers with "Please try again"
        _get(load)
    release.set()
    _settle()
    assert _get(Source()) == 1


def test_simultaneous_requests_share_one_load():
    release, results = threading.Event(), []
    source = Source()

    def load():
        release.wait(5)
        return source()

    threads = [threading.Thread(target=lambda: results.append(_get(load))) for _ in range(5)]
    for thread in threads:
        thread.start()
    time.sleep(0.05)
    release.set()
    for thread in threads:
        thread.join()
    assert (results, source.loads) == ([1] * 5, 1)


def test_a_redis_outage_falls_back_to_memory(monkeypatch):
    class Broken:
        def __getattr__(self, name):
            def fail(*args, **kwargs):
                raise RedisConnectionError("down")

            return fail

    monkeypatch.setattr(admin_cache.settings, "semantic_cache_backend", "redis")
    monkeypatch.setattr(admin_cache, "get_redis_client", Broken)
    source = Source()
    assert [_get(source), _get(source)] == [1, 1]


def test_a_new_rating_marks_the_organizations_results_as_old(monkeypatch):
    class Client:
        def list_runs(self, **kwargs):
            return [type("Run", (), {"extra": {"metadata": {"tenant_id": "tenant-a"}}})]

        def create_feedback(self, **kwargs):
            pass

    monkeypatch.setattr(feedback_service, "_langsmith_client", Client)
    source = Source()
    _get(source)
    feedback_service.submit_feedback("tenant-a", "run-1", False, None)
    _get(source)
    _settle()
    assert _get(source) == 2
