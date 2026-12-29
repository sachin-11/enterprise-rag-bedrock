from datetime import date, datetime

from pydantic import BaseModel, Field


class LatencyBucketRow(BaseModel):
    label: str
    count: int
    percentage: float


class OrgStatsResponse(BaseModel):
    query_count: int
    error_count: int
    error_rate: float
    total_cost: float
    avg_latency_s: float
    p50_latency_s: float
    p95_latency_s: float
    p99_latency_s: float
    latency_histogram: list[LatencyBucketRow]
    feedback_count: int
    feedback_positive_rate: float
    cache_hit_count: int
    cache_hit_rate: float
    estimated_cost_saved: float


class ErrorRow(BaseModel):
    run_id: str
    error: str
    start_time: datetime
    langsmith_url: str


class ErrorsResponse(BaseModel):
    errors: list[ErrorRow]


class OrgMemberRow(BaseModel):
    sub: str
    email: str
    enabled: bool
    status: str
    is_self: bool
    is_admin: bool
    # None when usage data could not be loaded, which is not the same as 0.
    query_count: int | None
    total_cost: float | None
    avg_latency_s: float | None = None


class MembersResponse(BaseModel):
    members: list[OrgMemberRow]


class RetryResponse(BaseModel):
    succeeded: bool
    error: str | None = None
    answer_preview: str | None = None


class KnowledgeGapRow(BaseModel):
    query: str
    occurrence_count: int
    last_asked: datetime


class KnowledgeGapsResponse(BaseModel):
    gaps: list[KnowledgeGapRow]


class AuditEventRow(BaseModel):
    actor_email: str
    action: str
    target: str | None = None
    details: str | None = None
    created_at: datetime
    notified_count: int | None = None


class AuditLogResponse(BaseModel):
    events: list[AuditEventRow]


class WatchdogStatsResponse(BaseModel):
    total_investigations: int
    succeeded_count: int
    exhausted_count: int
    skipped_count: int
    success_rate: float
    emails_sent_count: int


class LiveAnswerRow(BaseModel):
    question: str
    answer: str
    # None means the judge's score is missing, which is not the same as a fail.
    grounded: bool | None
    relevant: bool | None
    answered: bool | None
    issues: list[str]
    start_time: datetime
    langsmith_url: str


class LiveQualityResponse(BaseModel):
    # Rates are None until something has been scored, which is not the same as 0.
    sample_rate: float
    scored_count: int
    grounded_rate: float | None
    relevant_rate: float | None
    answered_rate: float | None
    answers: list[LiveAnswerRow]  # flagged ones first, then newest first


class EvalRunSummary(BaseModel):
    # None means not scored, which is not the same as a score of 0.
    run_id: str
    ran_at: datetime
    question_count: int
    avg_faithfulness: float | None
    avg_answer_relevancy: float | None
    avg_context_precision: float | None
    avg_context_recall: float | None


class EvalQuestionRow(BaseModel):
    question: str
    answer: str
    reference: str
    faithfulness: float | None
    answer_relevancy: float | None
    context_precision: float | None
    context_recall: float | None


class FeedbackTrendPoint(BaseModel):
    week_start: datetime
    week_end: datetime
    query_count: int
    feedback_count: int
    feedback_positive_rate: float


class FeedbackTrendResponse(BaseModel):
    # Oldest -> newest, one point per rolling 7-day window — lets an admin
    # see a satisfaction drop against prior weeks instead of only ever
    # seeing one window's aggregate rate with nothing to compare it to.
    points: list[FeedbackTrendPoint]


class EvalMistake(BaseModel):
    question: str
    answer: str
    reference: str


class EvalReportSummary(BaseModel):
    """One full quality run listed in eval/published_runs.json."""

    run_id: str
    ran_at: datetime
    dataset: str
    answer_model: str
    judge_model: str
    # Whether answer_model is the one this server answers with now. The prompt
    # may still have changed since the run; `note` says so when it has.
    is_live_model: bool
    git_commit: str
    note: str
    correct_count: int
    answerable_count: int
    refused_count: int
    unanswerable_count: int
    # None when the run did not include the security suite.
    security_passed: int | None
    security_total: int | None
    latency_p50_seconds: float | None
    gate_failures: list[str]  # empty means the gate passed
    mistakes: list[EvalMistake]


class EvalResponse(BaseModel):
    # Oldest -> newest, one entry per run of scripts/run_eval.py, for a
    # quality-over-time trend. Empty until that script has been run at least
    # once — this data isn't produced by live traffic.
    history: list[EvalRunSummary]
    latest_rows: list[EvalQuestionRow]
    reports: list[EvalReportSummary]


class BudgetResponse(BaseModel):
    limit: int  # LLM tokens per month; 0 means no budget is set
    used: int | None  # null when it could not be read
    resets_on: date
