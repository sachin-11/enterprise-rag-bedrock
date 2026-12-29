"""Org-scoped diagnostics for the per-organization admin dashboard.

Reads come from LangSmith (cost/latency/error data — see app/api/chat.py's
metadata tagging on every chat_query_pipeline run), never from a separate
store of our own; this module just queries and aggregates. Org-membership
actions (list/suspend/unsuspend) live in auth_service.py since they're
Cognito operations, not LangSmith ones — this module doesn't duplicate them.
"""

from __future__ import annotations

import bisect
import json
import statistics
import uuid
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from itertools import islice

from langsmith import Client
from langsmith.schemas import Feedback

from app.core.config import settings
from app.models.admin import (
    ErrorRow,
    FeedbackTrendPoint,
    KnowledgeGapRow,
    LatencyBucketRow,
    LiveAnswerRow,
    LiveQualityResponse,
    OrgStatsResponse,
    WatchdogStatsResponse,
)
from app.models.eval_case import DownvotedAnswer
from app.services import audit_service
from app.services.online_eval_service import GROUNDED_KEY, ANSWERED_KEY, RELEVANT_KEY, SAMPLED_TAG
from app.services.feedback_service import FEEDBACK_KEY

PIPELINE_RUN_NAME = "chat_query_pipeline"
LANGSMITH_APP_BASE_URL = "https://smith.langchain.com"
# Safety cap against an org with unbounded query volume turning a stats
# request into an unbounded fetch — good enough for a v1 admin dashboard.
# Applied client-side via itertools.islice, NOT as list_runs(limit=...): the
# SDK forwards `limit` straight through as the /runs/query page size with no
# internal chunking, and the API rejects anything over LANGSMITH_PAGE_SIZE.
MAX_RUNS_PER_QUERY = 5000
LANGSMITH_PAGE_SIZE = 100


class AdminError(Exception):
    """Raised for expected admin-service failures (run not found, wrong org, etc)."""


@dataclass
class UserBreakdownStats:
    query_count: int = 0
    total_cost: float = 0.0
    latencies_s: list[float] = field(default_factory=list)

    @property
    def avg_latency_s(self) -> float | None:
        return statistics.mean(self.latencies_s) if self.latencies_s else None


@lru_cache
def _langsmith_client() -> Client:
    # Cached for the same reason the ChatOpenAI clients are elsewhere in this
    # codebase — reuse the HTTP connection pool instead of a fresh one per call.
    return Client(api_key=settings.langsmith_api_key)


def _tenant_filter(tenant_id: str) -> str:
    # tenant_id is always a Cognito group name already constrained by
    # ORG_SLUG_PATTERN at signup (app/models/user.py) — never raw,
    # unvalidated user input reaching this string.
    return (
        f'and(eq(name, "{PIPELINE_RUN_NAME}"), '
        f'eq(metadata_key, "tenant_id"), eq(metadata_value, "{tenant_id}"))'
    )


def _latency_stats(latencies_s: list[float]) -> tuple[float, float, float, float]:
    """Returns (avg, p50, p95, p99). All zero if there's no latency data yet."""
    if not latencies_s:
        return 0.0, 0.0, 0.0, 0.0
    if len(latencies_s) == 1:
        only = latencies_s[0]
        return only, only, only, only

    avg = statistics.mean(latencies_s)
    p50 = statistics.median(latencies_s)
    quantiles_100 = statistics.quantiles(latencies_s, n=100)
    p95 = quantiles_100[94]
    p99 = quantiles_100[98]
    return avg, p50, p95, p99


# Upper edge (seconds) of each bucket but the last, which catches everything
# above LATENCY_BUCKET_EDGES_S[-1]. Picked around a "fast/ok/slow/very slow"
# split for a streamed RAG answer rather than generic round numbers — a
# real deployment with different latency characteristics should retune these.
LATENCY_BUCKET_EDGES_S = [0.3, 0.8, 2.0, 5.0]
LATENCY_BUCKET_LABELS = ["<300ms", "300ms–800ms", "800ms–2s", "2s–5s", ">5s"]


def _latency_histogram(latencies_s: list[float]) -> list[LatencyBucketRow]:
    """How many queries fell into each latency bucket — the answer to "how
    many users waited how long", which a single percentile number can't show
    (e.g. a fine p50/p95 can still hide a small but real slow tail)."""
    counts = [0] * len(LATENCY_BUCKET_LABELS)
    for value in latencies_s:
        counts[bisect.bisect_right(LATENCY_BUCKET_EDGES_S, value)] += 1

    total = len(latencies_s)
    return [
        LatencyBucketRow(label=label, count=count, percentage=(count / total) if total else 0.0)
        for label, count in zip(LATENCY_BUCKET_LABELS, counts)
    ]


def _feedback_stats(client: Client, run_ids: list[str]) -> tuple[int, float]:
    """Returns (feedback_count, positive_rate) for the given run_ids' "user_score" feedback.

    A run can be rated more than once (see feedback_service.py's known v1
    gap — a reload doesn't know a run was already rated) — every submission
    counts individually here, same as LangSmith's own feedback tab does.
    """
    if not run_ids:
        return 0, 0.0

    entries = list(
        islice(
            client.list_feedback(run_ids=run_ids, feedback_key=[FEEDBACK_KEY]),
            MAX_RUNS_PER_QUERY,
        )
    )
    if not entries:
        return 0, 0.0

    positive = sum(1 for entry in entries if entry.score)
    return len(entries), positive / len(entries)


def get_org_stats(tenant_id: str, days: int = 7) -> OrgStatsResponse:
    client = _langsmith_client()
    since = datetime.now(timezone.utc) - timedelta(days=days)

    rows = list(
        islice(
            client.list_runs(
                project_name=settings.langsmith_project,
                filter=_tenant_filter(tenant_id),
                start_time=since,
                select=["id", "start_time", "end_time", "total_cost", "status", "extra"],
            ),
            MAX_RUNS_PER_QUERY,
        )
    )

    query_count = len(rows)
    error_count = sum(1 for row in rows if row.status == "error")
    total_cost = sum(float(row.total_cost or 0) for row in rows)
    latencies_s = [
        (row.end_time - row.start_time).total_seconds()
        for row in rows
        if row.start_time is not None and row.end_time is not None
    ]
    avg_latency_s, p50_latency_s, p95_latency_s, p99_latency_s = _latency_stats(latencies_s)
    latency_histogram = _latency_histogram(latencies_s)
    feedback_count, feedback_positive_rate = _feedback_stats(client, [str(row.id) for row in rows])

    # cache_hit is only tagged once _run_rag_pipeline reaches the lookup
    # (i.e. not on a guardrail-blocked query, which returns before that
    # point) — the denominator is runs that actually got a cache verdict,
    # not every run in the window.
    cache_rows = [row for row in rows if (row.extra or {}).get("metadata", {}).get("cache_hit") is not None]
    cache_hits = [row for row in cache_rows if (row.extra or {}).get("metadata", {}).get("cache_hit")]
    cache_misses = [row for row in cache_rows if not (row.extra or {}).get("metadata", {}).get("cache_hit")]

    cache_hit_count = len(cache_hits)
    cache_hit_rate = (cache_hit_count / len(cache_rows)) if cache_rows else 0.0

    # A cache hit costs ~$0 (no LLM call) by construction — the number worth
    # showing an admin is what those hits would have cost as real pipeline
    # runs, estimated from what this org's own actual misses cost on
    # average in the same window. 0 with no miss data yet to estimate from
    # (rather than guessing), not because caching saved nothing.
    miss_total_cost = sum(float(row.total_cost or 0) for row in cache_misses)
    avg_miss_cost = (miss_total_cost / len(cache_misses)) if cache_misses else 0.0
    estimated_cost_saved = avg_miss_cost * cache_hit_count

    return OrgStatsResponse(
        query_count=query_count,
        error_count=error_count,
        error_rate=(error_count / query_count) if query_count else 0.0,
        total_cost=total_cost,
        avg_latency_s=avg_latency_s,
        p50_latency_s=p50_latency_s,
        p95_latency_s=p95_latency_s,
        p99_latency_s=p99_latency_s,
        latency_histogram=latency_histogram,
        feedback_count=feedback_count,
        feedback_positive_rate=feedback_positive_rate,
        cache_hit_count=cache_hit_count,
        cache_hit_rate=cache_hit_rate,
        estimated_cost_saved=estimated_cost_saved,
    )


def get_feedback_trend(tenant_id: str, weeks: int = 8) -> list[FeedbackTrendPoint]:
    """Feedback-positive-rate bucketed into `weeks` rolling 7-day windows,
    oldest first, ending now.

    get_org_stats() only ever computes one window's aggregate rate — on its
    own that can't answer "did satisfaction actually drop versus last week",
    since there's nothing in that single number to compare against. This
    buckets the same underlying LangSmith runs by week instead, so a drop
    (e.g. investigating a regression after shipping a change) is visible
    directly as a trend rather than requiring someone to have written down
    last week's number themselves.
    """
    client = _langsmith_client()
    now = datetime.now(timezone.utc)
    since = now - timedelta(weeks=weeks)

    rows = list(
        islice(
            client.list_runs(
                project_name=settings.langsmith_project,
                filter=_tenant_filter(tenant_id),
                start_time=since,
                select=["id", "start_time"],
            ),
            MAX_RUNS_PER_QUERY,
        )
    )

    # Bucketed by "how many whole 7-day periods before now", not calendar
    # weeks — consistent with how every other lookback here (`days`) is
    # already a rolling window ending now, not calendar-aligned.
    buckets: dict[int, list[str]] = defaultdict(list)
    for row in rows:
        if row.start_time is None:
            continue
        week_index = min((now - row.start_time).days // 7, weeks - 1)
        buckets[week_index].append(str(row.id))

    points = []
    for week_index in range(weeks - 1, -1, -1):
        run_ids = buckets.get(week_index, [])
        feedback_count, positive_rate = _feedback_stats(client, run_ids) if run_ids else (0, 0.0)
        week_end = now - timedelta(days=7 * week_index)
        week_start = week_end - timedelta(days=7)
        points.append(
            FeedbackTrendPoint(
                week_start=week_start,
                week_end=week_end,
                query_count=len(run_ids),
                feedback_count=feedback_count,
                feedback_positive_rate=positive_rate,
            )
        )
    return points


def get_recent_errors(tenant_id: str, limit: int = 20) -> list[ErrorRow]:
    client = _langsmith_client()

    rows = list(
        client.list_runs(
            project_name=settings.langsmith_project,
            filter=_tenant_filter(tenant_id),
            error=True,
            select=["id", "error", "start_time", "app_path"],
            limit=min(limit, LANGSMITH_PAGE_SIZE),
        )
    )
    rows.sort(key=lambda row: row.start_time or datetime.min.replace(tzinfo=timezone.utc), reverse=True)

    return [
        ErrorRow(
            run_id=str(row.id),
            error=row.error or "Unknown error",
            start_time=row.start_time,
            langsmith_url=f"{LANGSMITH_APP_BASE_URL}{row.app_path}" if row.app_path else LANGSMITH_APP_BASE_URL,
        )
        for row in rows
    ]


def get_user_breakdown(tenant_id: str, days: int = 7) -> dict[str, UserBreakdownStats]:
    """Per-user_id cost/latency breakdown within one org.

    LangSmith's filter grammar only supports one metadata_key/metadata_value
    pair per query, so this can't also filter by user_id server-side — it
    fetches every tenant-scoped run once (same base filter as
    get_org_stats) and groups by the user_id metadata client-side instead.
    """
    client = _langsmith_client()
    since = datetime.now(timezone.utc) - timedelta(days=days)

    rows = list(
        islice(
            client.list_runs(
                project_name=settings.langsmith_project,
                filter=_tenant_filter(tenant_id),
                start_time=since,
                select=["start_time", "end_time", "total_cost", "extra"],
            ),
            MAX_RUNS_PER_QUERY,
        )
    )

    breakdown: dict[str, UserBreakdownStats] = {}
    for row in rows:
        metadata = (row.extra or {}).get("metadata", {}) or {}
        user_id = metadata.get("user_id") or "unknown"
        stats = breakdown.setdefault(user_id, UserBreakdownStats())
        stats.query_count += 1
        stats.total_cost += float(row.total_cost or 0)
        if row.start_time is not None and row.end_time is not None:
            stats.latencies_s.append((row.end_time - row.start_time).total_seconds())

    return breakdown


def get_knowledge_gaps(tenant_id: str, days: int = 30, limit: int = 20) -> list[KnowledgeGapRow]:
    """Questions for which no retrieved chunk was clearly relevant — a hint at
    "what's missing from our docs."

    Uses the strong_source_count metadata tagged in chat.py's
    _run_rag_pipeline (see GAP_RELEVANCE_SCORE there for its accuracy), not a
    text match for phrases like "I don't know". Runs without that tag (older
    runs, cache hits) use source_count. Same client-side-grouping constraint
    as get_user_breakdown: the filter grammar only supports one
    metadata_key/metadata_value pair per query, so this can't filter by
    a count server-side alongside the tenant filter.

    Grouping is by exact (lowercased, stripped) query text — a real-world
    limitation: "What's our refund policy?" and "refund policy?" count as
    two different gaps rather than one. Good enough to point an admin at
    the right area; not a semantic-similarity clustering pass.
    """
    client = _langsmith_client()
    since = datetime.now(timezone.utc) - timedelta(days=days)

    rows = list(
        islice(
            client.list_runs(
                project_name=settings.langsmith_project,
                filter=_tenant_filter(tenant_id),
                start_time=since,
                select=["start_time", "extra", "inputs"],
            ),
            MAX_RUNS_PER_QUERY,
        )
    )

    gaps: dict[str, dict] = {}
    for row in rows:
        metadata = (row.extra or {}).get("metadata", {}) or {}
        if metadata.get("strong_source_count", metadata.get("source_count")) != 0:
            continue  # not tagged (e.g. guardrail-blocked) or found something — not a gap

        query_text = (row.inputs or {}).get("query", "").strip()
        if not query_text:
            continue

        key = query_text.lower()
        entry = gaps.setdefault(key, {"query": query_text, "count": 0, "last_asked": row.start_time})
        entry["count"] += 1
        if row.start_time is not None and (entry["last_asked"] is None or row.start_time > entry["last_asked"]):
            entry["last_asked"] = row.start_time

    ranked = sorted(gaps.values(), key=lambda entry: (entry["count"], entry["last_asked"]), reverse=True)
    return [
        KnowledgeGapRow(query=entry["query"], occurrence_count=entry["count"], last_asked=entry["last_asked"])
        for entry in ranked[:limit]
    ]


def _answer_texts(client: Client, run_ids: list[str]) -> dict[str, str]:
    """Reads outputs for only these runs: they also hold the sources, so are large."""
    if not run_ids:
        return {}
    rows = client.list_runs(
        project_name=settings.langsmith_project, id=run_ids, select=["id", "outputs"], limit=len(run_ids)
    )
    # The pipeline is a generator, so its output is the list of (kind, payload) events.
    return {
        str(row.id): "".join(data for kind, data in (row.outputs or {}).get("output") or [] if kind in ("token", "guardrail"))
        for row in rows
    }


def get_live_quality(tenant_id: str, days: int = 7, limit: int = 20) -> LiveQualityResponse:
    """Scores that online_eval_service attached to a sample of live answers."""
    client = _langsmith_client()
    rows = islice(
        client.list_runs(
            project_name=settings.langsmith_project,
            filter=_tenant_filter(tenant_id),
            start_time=datetime.now(timezone.utc) - timedelta(days=days),
            select=["id", "start_time", "extra", "inputs", "app_path"],
        ),
        MAX_RUNS_PER_QUERY,
    )
    sampled = {str(row.id): row for row in rows if ((row.extra or {}).get("metadata") or {}).get(SAMPLED_TAG)}

    scores: dict[str, dict[str, bool]] = defaultdict(dict)
    unsupported: dict[str, list[str]] = {}
    run_ids = list(sampled)
    for start in range(0, len(run_ids), LANGSMITH_PAGE_SIZE):
        for entry in client.list_feedback(
            run_ids=run_ids[start : start + LANGSMITH_PAGE_SIZE],
            feedback_key=[GROUNDED_KEY, RELEVANT_KEY, ANSWERED_KEY],
        ):
            scores[str(entry.run_id)][entry.key] = bool(entry.score)
            if entry.key == GROUNDED_KEY and entry.comment:
                unsupported[str(entry.run_id)] = json.loads(entry.comment)

    def rate(key: str) -> float | None:
        values = [s[key] for s in scores.values() if key in s]
        return sum(values) / len(values) if values else None

    issues: dict[str, list[str]] = {}
    for run_id, score in scores.items():
        issues[run_id] = [f"Not supported by the documents: {claim}" for claim in unsupported.get(run_id, [])]
        if score.get(RELEVANT_KEY) is False:
            issues[run_id].append("Does not address the question")
    shown = sorted(scores, key=lambda run_id: (bool(issues[run_id]), sampled[run_id].start_time), reverse=True)[:limit]
    answers = _answer_texts(client, shown)

    return LiveQualityResponse(
        sample_rate=settings.online_eval_sample_rate,
        scored_count=len(scores),
        grounded_rate=rate(GROUNDED_KEY),
        relevant_rate=rate(RELEVANT_KEY),
        answered_rate=rate(ANSWERED_KEY),
        answers=[
            LiveAnswerRow(
                question=(sampled[run_id].inputs or {}).get("query", ""),
                answer=answers.get(run_id, ""),
                grounded=scores[run_id].get(GROUNDED_KEY),
                relevant=scores[run_id].get(RELEVANT_KEY),
                answered=scores[run_id].get(ANSWERED_KEY),
                issues=issues[run_id],
                start_time=sampled[run_id].start_time,
                langsmith_url=f"{LANGSMITH_APP_BASE_URL}{sampled[run_id].app_path or ''}",
            )
            for run_id in shown
        ],
    )


def get_downvoted_answers(
    tenant_id: str, days: int = 30, limit: int = 20, exclude: Collection[str] = ()
) -> list[DownvotedAnswer]:
    """Answers whose latest rating is a thumbs down, newest first."""
    client = _langsmith_client()
    was_downvoted = f'eq(feedback_key, "{FEEDBACK_KEY}"), eq(feedback_score, 0)'
    rows = islice(
        client.list_runs(
            project_name=settings.langsmith_project,
            filter=f"and({_tenant_filter(tenant_id)}, {was_downvoted})",
            start_time=datetime.now(timezone.utc) - timedelta(days=days),
            select=["id", "start_time", "inputs"],
        ),
        MAX_RUNS_PER_QUERY,
    )
    runs = {str(row.id): row for row in rows if str(row.id) not in exclude}

    # A user can change their mind, and each click adds a rating.
    latest: dict[str, Feedback] = {}
    run_ids = list(runs)
    for start in range(0, len(run_ids), LANGSMITH_PAGE_SIZE):
        for entry in client.list_feedback(
            run_ids=run_ids[start : start + LANGSMITH_PAGE_SIZE], feedback_key=[FEEDBACK_KEY]
        ):
            run_id = str(entry.run_id)
            if run_id not in latest or entry.created_at > latest[run_id].created_at:
                latest[run_id] = entry

    shown = sorted(
        (run_id for run_id, entry in latest.items() if not entry.score),
        key=lambda run_id: runs[run_id].start_time,
        reverse=True,
    )[:limit]
    answers = _answer_texts(client, shown)
    return [
        DownvotedAnswer(
            run_id=run_id,
            question=(runs[run_id].inputs or {}).get("query", ""),
            answer=answers.get(run_id, ""),
            comment=latest[run_id].comment,
            is_follow_up=bool((runs[run_id].inputs or {}).get("chat_history")),
            asked_at=runs[run_id].start_time,
        )
        for run_id in shown
    ]


def get_tenant_run(tenant_id: str, run_id: str) -> tuple[dict, dict]:
    """One run's (inputs, metadata), only if it belongs to tenant_id.

    Re-verifying the run's own tenant_id metadata against the requesting
    admin's tenant_id (not just trusting the run_id) is the actual
    authorization check here: it stops an admin from using a run_id
    belonging to a different organization even if they guess/enumerate one.
    """
    try:
        uuid.UUID(run_id)
    except ValueError as exc:
        # LangSmith's API 422s on a non-UUID id filter rather than returning
        # an empty result — treat it the same as "not found" rather than
        # letting a malformed run_id from a client surface as a 500.
        raise AdminError("Run not found.") from exc

    client = _langsmith_client()
    rows = list(client.list_runs(run_ids=[run_id], select=["inputs", "extra"]))
    if not rows:
        raise AdminError("Run not found.")

    row = rows[0]
    metadata = (row.extra or {}).get("metadata", {}) or {}
    if metadata.get("tenant_id") != tenant_id:
        raise AdminError("Run not found.")  # deliberately the same message as "not found" — no cross-org existence leak

    return row.inputs or {}, metadata


def get_retry_inputs(tenant_id: str, run_id: str) -> dict:
    """Fetches a failed run's original (query, chat_history) so it can be
    re-run as a smoke test — see app/api/admin.py's retry endpoint."""
    inputs, _ = get_tenant_run(tenant_id, run_id)
    return {"query": inputs.get("query", ""), "chat_history": inputs.get("chat_history") or []}


_WATCHDOG_ACTIONS = {
    audit_service.ACTION_AUTO_RETRY_SUCCEEDED,
    audit_service.ACTION_AUTO_RETRY_EXHAUSTED,
    audit_service.ACTION_AUTO_INVESTIGATION_SKIPPED,
}


def get_watchdog_stats(tenant_id: str, days: int = 30) -> WatchdogStatsResponse:
    """Aggregates app/services/error_watchdog_service.py's own audit-log
    entries — how many times it ran, fixed things automatically, gave up
    and escalated, or sat out a cooldown, and how many admins it actually
    reached by email. Read from the audit log (not a separate counter)
    since every investigation already writes exactly one entry there.
    """
    events = audit_service.list_events_for_actions(tenant_id, days, _WATCHDOG_ACTIONS)

    succeeded_count = sum(1 for e in events if e.action == audit_service.ACTION_AUTO_RETRY_SUCCEEDED)
    exhausted_count = sum(1 for e in events if e.action == audit_service.ACTION_AUTO_RETRY_EXHAUSTED)
    skipped_count = sum(1 for e in events if e.action == audit_service.ACTION_AUTO_INVESTIGATION_SKIPPED)
    emails_sent_count = sum(e.notified_count or 0 for e in events if e.action == audit_service.ACTION_AUTO_RETRY_EXHAUSTED)

    total_investigations = succeeded_count + exhausted_count
    success_rate = succeeded_count / total_investigations if total_investigations else 0.0

    return WatchdogStatsResponse(
        total_investigations=total_investigations,
        succeeded_count=succeeded_count,
        exhausted_count=exhausted_count,
        skipped_count=skipped_count,
        success_rate=success_rate,
        emails_sent_count=emails_sent_count,
    )
