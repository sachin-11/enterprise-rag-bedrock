"""Reads offline RAG-quality eval runs produced by scripts/run_eval.py.

Those runs are a developer-triggered ragas evaluation (faithfulness, answer
relevancy, context precision/recall) against a fixed test set
(eval/test_qa.json) under a synthetic "eval-tenant" — not live production
traffic for any real org. So, unlike the rest of admin_service.py, this data
isn't tenant-scoped: every admin sees the same eval history, the same way
every developer sees the same CI results regardless of which org they
administer. This module only reads the JSON files scripts/run_eval.py
already writes — it doesn't run evaluations itself (ragas' judge-LLM calls
are too slow/costly to trigger from an admin page load).

results_*.json holds only ragas scores. report_*.json holds the full run:
correctness, the gate, security and the wrong answers. Reports are shown only
when eval/published_runs.json lists them, so a partial run used to tune a
prompt is never shown as a score for the whole app.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from app.core.config import settings
from app.core.llm import _model_id
from app.evaluation.gate import gate_failures, load_thresholds
from app.models.admin import EvalMistake, EvalQuestionRow, EvalReportSummary, EvalRunSummary

EVAL_RESULTS_DIR = Path(__file__).resolve().parent.parent.parent / "eval"
_RESULT_FILENAME_RE = re.compile(r"^results_(\d{8}T\d{6}Z)\.json$")
_METRIC_FIELDS = ("faithfulness", "answer_relevancy", "context_precision", "context_recall")


def _parse_run_timestamp(filename: str) -> datetime | None:
    match = _RESULT_FILENAME_RE.match(filename)
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def _list_result_files() -> list[tuple[datetime, Path]]:
    """(ran_at, path) for every results_*.json file, oldest first. Anything
    not matching the timestamp naming scripts/run_eval.py uses is ignored
    rather than raising — this reads a directory a human/script can add
    stray files to."""
    if not EVAL_RESULTS_DIR.is_dir():
        return []
    dated = [
        (ran_at, path)
        for path in EVAL_RESULTS_DIR.glob("results_*.json")
        if (ran_at := _parse_run_timestamp(path.name)) is not None
    ]
    dated.sort(key=lambda pair: pair[0])
    return dated


def _load_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _average(rows: list[dict], field: str) -> float | None:
    # null means the judge returned no score (ragas writes NaN); counting it as
    # 0 would report a judge failure as a quality drop.
    values = [row[field] for row in rows if row.get(field) is not None]
    return sum(values) / len(values) if values else None


def _summarize(ran_at: datetime, path: Path, rows: list[dict]) -> EvalRunSummary:
    return EvalRunSummary(
        run_id=path.stem.removeprefix("results_"),
        ran_at=ran_at,
        question_count=len(rows),
        avg_faithfulness=_average(rows, "faithfulness"),
        avg_answer_relevancy=_average(rows, "answer_relevancy"),
        avg_context_precision=_average(rows, "context_precision"),
        avg_context_recall=_average(rows, "context_recall"),
    )


def get_eval_history() -> list[EvalRunSummary]:
    """One summary per eval run, oldest first — for a quality-over-time trend."""
    return [_summarize(ran_at, path, _load_rows(path)) for ran_at, path in _list_result_files()]


def get_latest_eval_rows() -> list[EvalQuestionRow]:
    """Per-question detail from the most recent eval run, or [] if none exist yet."""
    files = _list_result_files()
    if not files:
        return []
    _, latest_path = files[-1]
    return [
        EvalQuestionRow(
            question=row.get("user_input", ""),
            answer=row.get("response", ""),
            reference=row.get("reference", ""),
            faithfulness=row.get("faithfulness"),
            answer_relevancy=row.get("answer_relevancy"),
            context_precision=row.get("context_precision"),
            context_recall=row.get("context_recall"),
        )
        for row in _load_rows(latest_path)
    ]


def _summarize_report(run_id: str, note: str) -> EvalReportSummary:
    report = json.loads((EVAL_RESULTS_DIR / f"report_{run_id}.json").read_text(encoding="utf-8"))
    config, rows = report["config"], report["quality_rows"]
    answerable = [r for r in rows if r["answerable"]]
    unanswerable = [r for r in rows if not r["answerable"]]
    # Not judged counts as wrong here, so a failed judge can't hide a case.
    wrong = [r for r in answerable if r.get("correct") is not True]
    not_refused = [r for r in unanswerable if r.get("refused") is not True]
    security = report.get("security_rows")
    return EvalReportSummary(
        run_id=run_id,
        ran_at=datetime.strptime(run_id, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc),
        dataset=config["dataset"],
        answer_model=config["answer_model"],
        judge_model=config["judge_model"],
        is_live_model=config["answer_model"] == _model_id("answer", settings.llm_provider),
        git_commit=config["git_commit"][:7],
        note=note,
        correct_count=len(answerable) - len(wrong),
        answerable_count=len(answerable),
        refused_count=len(unanswerable) - len(not_refused),
        unanswerable_count=len(unanswerable),
        security_passed=None if security is None else sum(r["status"] == "pass" for r in security),
        security_total=None if security is None else len(security),
        latency_p50_seconds=report["quality"]["latency_p50_seconds"],
        gate_failures=gate_failures(report, load_thresholds()),
        mistakes=[
            EvalMistake(question=r["question"], answer=r["answer"] or "", reference=r["reference"] or "")
            for r in wrong + not_refused
        ],
    )


@lru_cache(maxsize=1)  # the files only change with a deploy
def get_published_reports() -> list[EvalReportSummary]:
    """The runs in eval/published_runs.json, in that file's order."""
    published = json.loads((EVAL_RESULTS_DIR / "published_runs.json").read_text(encoding="utf-8"))
    return [_summarize_report(entry["run_id"], entry["note"]) for entry in published]
