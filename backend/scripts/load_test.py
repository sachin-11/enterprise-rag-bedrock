"""How many people can ask questions at the same time?

Starts the real app and sends it streamed chat questions from more and more
simultaneous users, each asking again as soon as an answer ends. Everything
outside the app (LLM, Bedrock, S3, DynamoDB, Cohere) is replaced by a fixed
delay, so a run costs nothing and shows only the app's own limits: threads,
the event loop, streaming and the access checks. It does not measure the
providers' speed or rate limits, or the cost of real network connections.

Usage:
    poetry run python scripts/load_test.py
    poetry run python scripts/load_test.py --users 50 100 --seconds 10
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

# Assumed delays in seconds, roughly what one question costs in production.
KB_SEARCH = 0.6
ACL_READ = 0.04
RERANK = 0.4
REWRITE = 0.8
DATABASE = 0.015
FIRST_TOKEN = 1.0
TOKENS, TOKEN_GAP = 30, 0.05
CHUNKS, DOCUMENTS = 20, 8
# The least time a follow-up question can take: what users see without any waiting.
IDEAL_FIRST_TOKEN = REWRITE + KB_SEARCH + ACL_READ + RERANK + FIRST_TOKEN + 2 * DATABASE


def serve(port: int) -> None:
    # Set before the app is imported. Fake keys: a call that isn't replaced below must fail, not cost money.
    os.environ.update(
        {
            **{name: "load-test" for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "OPENAI_API_KEY")},
            **{name: "load-test" for name in ("ANTHROPIC_API_KEY", "COHERE_API_KEY", "S3_BUCKET_NAME", "BEDROCK_KB_ID")},
            **{name: "false" for name in ("LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING", "RATE_LIMIT_ENABLED")},
            **{name: "false" for name in ("ERROR_WATCHDOG_ENABLED", "GUARDRAIL_REQUIRED", "AGENTIC_SEARCH_ENABLED")},
            "AWS_REGION": "us-east-1",
            "LLM_FALLBACK_PROVIDER": "",
            "BEDROCK_GUARDRAIL_ID": "",
            "ONLINE_EVAL_SAMPLE_RATE": "0",
            "TENANT_MONTHLY_TOKEN_BUDGET": "0",
        }
    )
    from dataclasses import replace
    from datetime import datetime, timezone
    from types import SimpleNamespace

    import anyio.to_thread
    import uvicorn

    from app.api import chat
    from app.core.dependencies import get_current_user
    from app.main import app
    from app.models.conversation import ConversationDetail, ConversationSummary, MessageRecord
    from app.models.user import CurrentUser
    from app.services.bedrock_kb_service import KBRetrievalResult
    from app.services.retrieval import authorizer, gateway

    now = datetime.now(timezone.utc)
    chunks = [
        KBRetrievalResult(
            chunk_id=f"chunk-{i}",
            text=f"Paragraph {i} of the travel policy. " * 40,
            score=0.9,
            doc_name=f"policy-{i % DOCUMENTS}.pdf",
            metadata={"tenant_id": "load", "uploaded_by": "user"},
            s3_uri=f"s3://load-test/load/doc-{i % DOCUMENTS}/policy.pdf",
        )
        for i in range(CHUNKS)
    ]
    history = [MessageRecord(role=role, content="Earlier message", created_at=now) for role in ("user", "assistant")]
    summary = {"conversation_id": "c-1", "title": "Load test", "created_at": now, "updated_at": now}

    def after(seconds: float, make):
        def call(*args, **kwargs):
            time.sleep(seconds)  # holds a worker thread, as the real blocking client does
            return make(*args, **kwargs)

        return call

    class Answer:
        async def astream(self, messages):
            await asyncio.sleep(FIRST_TOKEN)
            for i in range(TOKENS):
                yield SimpleNamespace(content=f"Sentence {i}. ")
                await asyncio.sleep(TOKEN_GAP)

    gateway.retrieve_from_kb = after(KB_SEARCH, lambda *args: list(chunks))
    acl = {"tenant_id": "load", "uploaded_by": "user", "shared_with": []}
    authorizer._current_acl = after(ACL_READ, lambda key: acl)
    chat.rerank_candidates = after(RERANK, lambda query, found, top_n: [replace(chunk) for chunk in found[:top_n]])
    chat.rewrite_query = after(REWRITE, lambda query, *args: query)
    chat.get_conversation = after(DATABASE, lambda *args: ConversationDetail(**summary, messages=history))
    chat.get_history_summary = after(DATABASE, lambda *args: ("", 0))
    chat.create_conversation = after(DATABASE, lambda *args: ConversationSummary(**summary))
    chat.append_message = after(DATABASE, lambda *args: None)
    chat.touch_conversation = after(DATABASE, lambda *args: None)
    chat._get_answer_llm = Answer
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="user", email="user@example.com", tenant_id="load", is_admin=False
    )

    waiting = {"peak": 0}

    async def watch_threads():
        while True:
            state = anyio.to_thread.current_default_thread_limiter().statistics()
            waiting.update(peak=max(waiting["peak"], state.tasks_waiting), threads=state.total_tokens)
            await asyncio.sleep(0.01)

    @app.get("/load-test/threads")
    async def threads() -> dict:
        """The longest queue for a worker thread since the last call."""
        if "task" not in waiting:
            waiting["task"] = asyncio.create_task(watch_threads())
            await asyncio.sleep(0.05)
        result = {"threads": waiting["threads"], "peak_waiting": waiting["peak"]}
        waiting["peak"] = 0
        return result

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="error")


async def ask(client) -> tuple[float, float] | None:
    """(seconds to the first text, seconds to the end), or None if the answer was not complete."""
    started = time.perf_counter()
    first = None
    done = False
    try:
        async with client.stream("POST", "/chat/query", json={"query": "What is the hotel limit?", "conversation_id": "c-1"}) as response:
            async for line in response.aiter_lines():
                if not line.startswith("data: "):
                    continue
                kind = json.loads(line[6:])["type"]
                if kind == "token" and first is None:
                    first = time.perf_counter() - started
                done = done or kind == "done"
    except Exception as exc:
        print(f"  failed: {exc!r}", file=sys.stderr)
        return None
    return (first, time.perf_counter() - started) if done and first is not None else None


def p95(values: list[float]) -> float:
    return sorted(values)[min(len(values) - 1, int(len(values) * 0.95))]


async def measure(url: str, users: int, seconds: float) -> dict:
    import httpx

    limits = httpx.Limits(max_connections=users + 1, max_keepalive_connections=users + 1)
    async with httpx.AsyncClient(base_url=url, limits=limits, timeout=60) as client:
        await client.get("/load-test/threads")
        results = []
        started = time.perf_counter()

        async def user(number: int):
            await asyncio.sleep(number / users)  # arrive over one second, not in one instant
            while time.perf_counter() - started < seconds:
                results.append(await ask(client))

        await asyncio.gather(*(user(number) for number in range(users)))
        elapsed = time.perf_counter() - started
        threads = (await client.get("/load-test/threads")).json()
    answered = [result for result in results if result]
    if not answered:
        raise SystemExit("No question was answered; see the errors above.")
    first, total = zip(*answered)
    return {
        "users": users,
        "questions": len(results),
        "failed": len(results) - len(answered),
        "per_second": len(answered) / elapsed,
        "first_p50": statistics.median(first),
        "first_p95": p95(list(first)),
        "total_p95": p95(list(total)),
        **threads,
    }


async def run(args: argparse.Namespace) -> None:
    import httpx

    url = f"http://127.0.0.1:{args.port}"
    server = subprocess.Popen([sys.executable, __file__, "--serve", "--port", str(args.port)], cwd=BACKEND_DIR)
    try:
        async with httpx.AsyncClient() as client:
            for _ in range(120):
                if server.poll() is not None:
                    raise SystemExit("The app did not start.")
                try:
                    await client.get(f"{url}/load-test/threads")
                    break
                except httpx.TransportError:
                    await asyncio.sleep(0.5)
        print(f"Without any waiting, the first text takes {IDEAL_FIRST_TOKEN:.1f}s.\n")
        print("users  questions  failed  per second  first text p50   p95   whole answer p95  threads  waiting (peak)")
        for users in args.users:
            r = await measure(url, users, args.seconds)
            print(
                f"{r['users']:5}  {r['questions']:9}  {r['failed']:6}  {r['per_second']:10.1f}  {r['first_p50']:13.1f}s"
                f"  {r['first_p95']:3.1f}s  {r['total_p95']:15.1f}s  {r['threads']:7.0f}  {r['peak_waiting']:14}",
                flush=True,
            )
    finally:
        server.terminate()
        server.wait(10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--users", type=int, nargs="+", default=[10, 50, 100, 200])
    parser.add_argument("--seconds", type=float, default=10, help="How long users keep asking, per level")
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    serve(arguments.port) if arguments.serve else asyncio.run(run(arguments))
