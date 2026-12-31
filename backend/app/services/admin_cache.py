"""Keeps the results of slow LangSmith reads for the admin page.

A result older than FRESH_SECONDS is still returned at once, while a new one is
loaded in the background. So the page waits for LangSmith only when nothing is
stored yet, and keeps working while LangSmith is down.

Stored in Redis or in memory, chosen by SEMANTIC_CACHE_BACKEND like the answer
cache. In memory, each server has its own. Every key contains the organization.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, TypeVar
from urllib.parse import urlencode

from langsmith.utils import LangSmithRequestTimeout
from pydantic import TypeAdapter
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.redis import get_redis_client

logger = logging.getLogger(__name__)
T = TypeVar("T")

FRESH_SECONDS = 5 * 60
KEEP_SECONDS = 24 * 3600
FIRST_LOAD_TIMEOUT_SECONDS = 30.0
MAX_MEMORY_ENTRIES = 1000

# Few on purpose: LangSmith rejects bursts of run queries, and each rejection costs 5 to 8 seconds.
_loader = ThreadPoolExecutor(max_workers=4, thread_name_prefix="admin-cache")
_lock = threading.Lock()
_loading: dict[str, Future] = {}
_memory: dict[str, tuple[float, str]] = {}  # key -> (expires at, value)


def _prefix(tenant_id: str) -> str:
    return f"admin-cache:{hashlib.sha256(tenant_id.encode()).hexdigest()[:32]}"


def _version_key(tenant_id: str) -> str:
    return f"{_prefix(tenant_id)}:version"


def _read(*keys: str) -> list[str | None]:
    if settings.semantic_cache_backend == "redis":
        try:
            return get_redis_client().mget(keys)
        except RedisError as exc:
            logger.warning("The admin cache can't be read from Redis: %s", exc)
    now = time.time()
    with _lock:
        entries = [_memory.get(key) for key in keys]
    return [entry[1] if entry and entry[0] > now else None for entry in entries]


def _write(key: str, value: str) -> None:
    if settings.semantic_cache_backend == "redis":
        try:
            get_redis_client().set(key, value, ex=KEEP_SECONDS)
            return
        except RedisError as exc:
            logger.warning("The admin cache can't be written to Redis: %s", exc)
    with _lock:
        _memory.pop(key, None)  # so that the dict stays ordered by age
        _memory[key] = (time.time() + KEEP_SECONDS, value)
        while len(_memory) > MAX_MEMORY_ENTRIES:
            del _memory[next(iter(_memory))]


def invalidate(tenant_id: str) -> None:
    """Marks everything stored for the organization as out of date. Never raises."""
    _write(_version_key(tenant_id), uuid.uuid4().hex)


def get(tenant_id: str, name: str, params: dict[str, Any], load: Callable[[], T], result_type: Any) -> T:
    """The stored result of `load`. `params` must hold everything besides the organization that changes it."""
    key = f"{_prefix(tenant_id)}:{name}:{urlencode(sorted(params.items()))}"
    adapter = TypeAdapter(result_type)
    stored, version = _read(key, _version_key(tenant_id))
    if stored is not None:
        entry = json.loads(stored)
        if entry["version"] != version or time.time() - entry["saved_at"] > FRESH_SECONDS:
            _start(key, version, load, adapter)
        return adapter.validate_python(entry["value"])
    try:
        return _start(key, version, load, adapter).result(timeout=FIRST_LOAD_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        # It goes on loading, so trying again soon is likely to work.
        raise LangSmithRequestTimeout(f"Loading {name} takes too long") from exc


def _start(key: str, version: str | None, load: Callable[[], T], adapter: TypeAdapter) -> Future:
    """Loads and stores a result, unless that is already happening."""

    def run() -> T:
        try:
            value = load()
            # With the version from before loading: feedback that arrived meanwhile may be missing.
            entry = {"version": version, "saved_at": time.time(), "value": adapter.dump_python(value, mode="json")}
            _write(key, json.dumps(entry))
            return value
        except Exception:
            logger.warning("Loading admin data failed (%s)", key, exc_info=True)
            raise
        finally:
            with _lock:
                _loading.pop(key, None)

    with _lock:
        if key not in _loading:
            _loading[key] = _loader.submit(run)
        return _loading[key]
