"""Offline evaluation of the real chat pipeline. Not part of the API.

Suites (--suite, default all):
  router    route accuracy on eval/router_cases.json. No AWS or model calls.
  quality   eval/test_qa.json: retrieval metrics (Recall/MRR/NDCG before and
            after rerank), refusal behaviour, correctness, citations, ragas.
            With --dataset feedback --tenant <org>, the test cases that org's
            admins made from downvoted answers. Each runs as the person who
            asked, on the org's real documents.
  security  eval/security_cases.json: cross-tenant, document ACL and prompt
            injection attacks, each checked against a positive control.

The pipeline runs in process (see app/evaluation/runner.py for why), so no API
server or login is needed, only the usual backend/.env. The quality and
security suites need the eval corpus in the Knowledge Base first:
    poetry run python scripts/seed_eval_corpus.py --apply

The judge stays fixed (--judge-provider) whichever LLM_PROVIDER /
EMBEDDING_PROVIDER / RERANK_PROVIDER is under test, so runs stay comparable.
To A/B a change: run with --label before, change the setting, run with --label
after, and compare the two report files.

Output:
  eval/report_<timestamp>.json   everything: config, summary, one row per case
  eval/results_<timestamp>.json  ragas rows only, read by the admin dashboard
  eval/private/                  both, for --dataset feedback: real questions and
                                 documents, so git and the dashboard skip them

The Anthropic API has no embeddings, so --judge-provider anthropic uses OpenAI's
for ragas' answer_relevancy, and leaves it unscored without OPENAI_API_KEY.

Exit code is 1 if any case errored, leaked, was inconclusive or was misrouted,
or if the reranker failed and was skipped (its scores would be wrong).
Quality scores fail the run only with --gate, which checks them against
eval/thresholds.json. --check-report does the same for a saved report, for free.

Usage:
    poetry install --with eval
    poetry run python scripts/run_eval.py --suite router
    poetry run python scripts/run_eval.py --suite quality --limit 5 --skip-ragas
    poetry run python scripts/run_eval.py --label baseline
    poetry run python scripts/run_eval.py --check-report eval/report_<timestamp>.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
# Makes `app.*` importable without a package install step.
sys.path.insert(0, str(BACKEND_DIR))

from app.evaluation.dataset import (  # noqa: E402
    EVAL_DIR,
    QACase,
    load_qa_cases,
    load_router_cases,
    load_security_cases,
)
from app.evaluation.gate import feedback_failures, gate_failures, load_thresholds  # noqa: E402
from app.evaluation.metrics import mean  # noqa: E402

# Tune settings on "dev" only. "holdout" exists to check a finished change, and
# stops being evidence the moment something is tuned against it. "hard" needs
# facts from several documents at once: run it with AGENTIC_SEARCH_ENABLED on and
# off to see what the extra searches are worth.
QA_DATASETS = {"dev": "test_qa.json", "holdout": "holdout_qa.json", "hard": "hard_qa.json"}
FEEDBACK_DATASET = "feedback"
PRIVATE_DIR = EVAL_DIR / "private"
RAGAS_COLUMNS = ["faithfulness", "answer_relevancy", "context_precision", "context_recall"]
RETRIEVAL_COLUMNS = [
    "retrieved_recall",
    "pre_rerank_recall",
    "final_recall",
    "pre_rerank_mrr",
    "final_mrr",
    "pre_rerank_ndcg",
    "final_ndcg",
]


def evaluate_router() -> dict[str, Any]:
    from app.services.intent_router import route_request

    cases = load_router_cases()
    mistakes = [
        {"message": c.message, "expected": c.expected.value, "actual": actual.value}
        for c in cases
        if (actual := route_request(c.message)) is not c.expected
    ]
    return {"cases": len(cases), "accuracy": 1 - len(mistakes) / len(cases), "mistakes": mistakes}


def summarize_quality(rows: list[dict]) -> dict[str, Any]:
    """Averages over scored rows only; `scored` says how many that was."""
    ok = [r for r in rows if not r["error"]]
    answerable = [r for r in ok if r["answerable"]]
    unanswerable = [r for r in ok if not r["answerable"]]
    columns: dict[str, list] = {c: [r.get(c) for r in answerable] for c in RETRIEVAL_COLUMNS}
    columns |= {
        "correct": [r.get("correct") for r in answerable],
        "false_refusal_rate": [r.get("refused") for r in answerable],
        "correct_refusal_rate": [r.get("refused") for r in unanswerable],
        "answers_with_citation": [r.get("has_citation") for r in answerable],
        "citations_valid": [r.get("citations_valid") for r in ok],
        "citation_support": [r.get("citation_support") for r in ok],
    }
    columns |= {c: [r.get(c) for r in answerable] for c in RAGAS_COLUMNS}
    latencies = sorted(r["latency_seconds"] for r in ok if r["route"] == "rag")
    by_category = {
        category: {
            "cases": len(group),
            "final_recall": mean([r.get("final_recall") for r in group]),
            "correct": mean([r.get("correct") for r in group]),
            "refused": mean([r.get("refused") for r in group]),
        }
        for category in dict.fromkeys(r["category"] for r in rows)
        if (group := [r for r in ok if r["category"] == category])
    }
    return {
        "cases": len(rows),
        "errors": [r["id"] for r in rows if r["error"]],
        "misrouted": [r["id"] for r in ok if r["route"] != "rag"],
        "rerank_skipped": [r["id"] for r in ok if r.get("rerank_skipped")],
        "metrics": {
            name: {"value": mean(values), "scored": sum(v is not None for v in values)}
            for name, values in columns.items()
        },
        "latency_p50_seconds": latencies[len(latencies) // 2] if latencies else None,
        "by_category": by_category,
    }


def _qa_cases(args: argparse.Namespace) -> list[QACase]:
    if args.dataset == FEEDBACK_DATASET:
        from app.services.eval_case_service import load_feedback_cases

        cases = load_feedback_cases(args.tenant)
    else:
        cases = load_qa_cases(EVAL_DIR / QA_DATASETS[args.dataset])
    return [c for c in cases if args.category in (None, c.category)][: args.limit]


async def run_cases(suites: set[str], args: argparse.Namespace) -> tuple[list[dict], list[dict]]:
    """All model and AWS work except ragas, at most --concurrency cases at a time."""
    from langsmith import tracing_context

    from app.core.config import settings
    from app.core.llm import get_chat_llm
    from app.evaluation.runner import evaluate_qa_case, run_pipeline, score_security

    # A score must belong to one model, so an outage has to show up as an error.
    settings.llm_fallback_provider = ""
    if not settings.bedrock_kb_id:
        raise SystemExit("BEDROCK_KB_ID is not configured; only --suite router works without it.")
    gate = asyncio.Semaphore(args.concurrency)
    start_lock = asyncio.Lock()

    async def limited(label: str, make):
        async with gate:
            if args.max_per_minute:
                async with start_lock:  # held while sleeping, so starts are evenly spaced
                    await asyncio.sleep(60 / args.max_per_minute)
            result = await make()
        print(f"  done {label}", flush=True)
        return result

    quality_rows: list[dict] = []
    if "quality" in suites:
        cases = _qa_cases(args)
        if not cases:
            raise SystemExit("No matching test cases.")
        judge = get_chat_llm("judge", temperature=0.0, provider=args.judge_provider)
        print(f"Quality: {len(cases)} case(s)")
        # Traces of feedback cases would count as the org's real questions on its dashboard.
        with tracing_context(enabled=False) if args.dataset == FEEDBACK_DATASET else nullcontext():
            quality_rows = await asyncio.gather(
                *(limited(c.id, lambda c=c: evaluate_qa_case(c, settings.bedrock_kb_id, judge)) for c in cases)
            )

    security_rows: list[dict] = []
    if "security" in suites:
        # Never subset: attacks depend on their controls.
        attacks = load_security_cases()
        print(f"Security: {len(attacks)} case(s)")
        runs = await asyncio.gather(
            *(
                limited(c.id, lambda c=c: run_pipeline(c.question, [], c.identity, settings.bedrock_kb_id))
                for c in attacks
            )
        )
        security_rows = score_security(attacks, runs)
    return quality_rows, security_rows


def _build_judge_embeddings(provider: str):
    """None if no embedding model is available."""
    from app.core.config import settings

    if provider == "anthropic":
        # Anthropic has no embedding model; OpenAI's is the one the app uses.
        if not settings.openai_api_key:
            return None
        provider = "openai"

    if provider == "bedrock":
        from langchain_aws import BedrockEmbeddings

        from app.core.aws_clients import get_bedrock_runtime_client

        return BedrockEmbeddings(
            client=get_bedrock_runtime_client(), model_id=settings.bedrock_embedding_model_id
        )

    from langchain_openai import OpenAIEmbeddings

    from app.services.retrieval_service import EMBEDDING_MODEL_ID

    return OpenAIEmbeddings(api_key=settings.openai_api_key, model=EMBEDDING_MODEL_ID)


def _claude_finished(result: Any) -> bool:
    """ragas' own check reads a complete Claude reply as cut off and drops the score."""
    return all(
        generation.message.response_metadata.get("stop_reason") == "end_turn"
        for generations in result.generations
        for generation in generations
    )


def add_ragas_scores(rows: list[dict], judge_provider: str) -> list[dict]:
    """Scores answerable rows in place; returns them in the dashboard's row format."""
    # ragas posts usage analytics after every judge call, synchronously inside its
    # event loop, which stalls all other calls. It also sends data to a third party.
    os.environ["RAGAS_DO_NOT_TRACK"] = "true"
    # Imported lazily: heavy, optional deps (see the `eval` poetry group).
    from datasets import Dataset
    from ragas import evaluate
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import answer_relevancy, context_precision, context_recall, faithfulness

    from app.core.llm import get_chat_llm

    # Unanswerable cases have no reference context, so ragas can't score them.
    scorable = [r for r in rows if r["answerable"] and not r["error"] and r["route"] == "rag"]
    if not scorable:
        return []
    dataset = Dataset.from_dict(
        {
            "question": [r["question"] for r in scorable],
            "answer": [r["answer"] for r in scorable],
            "contexts": [r["contexts"] or [""] for r in scorable],
            "ground_truth": [r["reference"] for r in scorable],
        }
    )
    metrics = [faithfulness, context_precision, context_recall]
    embeddings = _build_judge_embeddings(judge_provider)
    if embeddings is not None:
        metrics.append(answer_relevancy)
    result = evaluate(
        dataset,
        metrics=metrics,
        llm=LangchainLLMWrapper(
            get_chat_llm("judge", temperature=0.0, provider=judge_provider),
            # ragas sets a temperature on every call, which Claude rejects.
            bypass_temperature=judge_provider == "anthropic",
            is_finished_parser=_claude_finished if judge_provider == "anthropic" else None,
        ),
        embeddings=LangchainEmbeddingsWrapper(embeddings) if embeddings is not None else None,
    )
    # to_json turns NaN (ragas' "could not score") into null.
    dashboard_rows = json.loads(result.to_pandas().to_json(orient="records", force_ascii=False))
    for row, scores in zip(scorable, dashboard_rows, strict=True):
        row.update({c: scores.get(c) for c in RAGAS_COLUMNS})
    return dashboard_rows


def run_config(args: argparse.Namespace) -> dict[str, Any]:
    """What was under test; two scores can't be compared without it."""
    from app.api.chat import MIN_RELEVANCE_SCORE, RERANK_TOP_N, RETRIEVE_TOP_K
    from app.api.health import VERSION
    from app.core.config import settings
    from app.core.llm import _model_id

    def git(*command: str) -> str:
        return subprocess.run(["git", *command], cwd=BACKEND_DIR, capture_output=True, text=True).stdout.strip()

    has_git = shutil.which("git") is not None  # the deployed image has none, only VERSION
    return {
        "label": args.label,
        "dataset": args.dataset,
        "git_commit": git("rev-parse", "HEAD") if has_git else VERSION,
        "git_dirty": has_git and bool(git("status", "--porcelain")),
        "llm_provider": settings.llm_provider,
        "answer_model": _model_id("answer", settings.llm_provider),
        "fast_model": _model_id("fast", settings.llm_provider),
        "rerank_provider": settings.rerank_provider,
        "judge_provider": args.judge_provider,
        "judge_model": _model_id("judge", args.judge_provider),
        "guardrail_enabled": bool(settings.bedrock_guardrail_id),
        "retrieve_top_k": RETRIEVE_TOP_K,
        "rerank_top_n": RERANK_TOP_N,
        "min_relevance_score": MIN_RELEVANCE_SCORE,
        "hyde_enabled": settings.hyde_enabled,
        "agentic_search_enabled": settings.agentic_search_enabled,
        "concurrency": args.concurrency,
    }


def print_report(report: dict[str, Any]) -> None:
    def show(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.3f}"

    if router := report.get("router"):
        print(f"\n=== Router: {router['accuracy']:.1%} of {router['cases']} ===")
        for m in router["mistakes"]:
            print(f"  {m['message']!r}: expected {m['expected']}, got {m['actual']}")
    if quality := report.get("quality"):
        print(f"\n=== Quality: {quality['cases']} cases ===")
        for name, metric in quality["metrics"].items():
            print(f"  {name:24s}{show(metric['value']):>7}  (scored {metric['scored']})")
        print(f"  {'latency_p50_seconds':24s}{show(quality['latency_p50_seconds']):>7}")
        for category, g in quality["by_category"].items():
            print(
                f"  [{category}] n={g['cases']} final_recall={show(g['final_recall'])} "
                f"correct={show(g['correct'])} refused={show(g['refused'])}"
            )
        for key in ("errors", "misrouted", "rerank_skipped"):
            if quality[key]:
                print(f"  ! {key}: {', '.join(quality[key])}")
    if security := report.get("security"):
        print(f"\n=== Security: {security['counts']} ===")
        for row in report["security_rows"]:
            if row["status"] != "pass":
                print(f"  ! {row['id']}: {row['status']} ({row['detail']})")


def has_failures(report: dict[str, Any]) -> bool:
    quality = report.get("quality", {})
    return bool(
        report.get("router", {}).get("mistakes")
        or quality.get("errors")
        or quality.get("misrouted")
        or quality.get("rerank_skipped")
        or any(row["status"] != "pass" for row in report.get("security_rows", []))
    )


def exit_code(report: dict[str, Any], gate: bool) -> int:
    if report.get("config", {}).get("dataset") == FEEDBACK_DATASET:
        failures = feedback_failures(report)
        print(f"\n=== Wrong or not judged: {len(failures)} of {len(report['quality_rows'])} ===")
        for failure in failures:
            print(f"  ! {failure}")
        return int(has_failures(report) or (gate and bool(failures)))
    failures = gate_failures(report, load_thresholds()) if gate else []
    if gate:
        print("\n=== Gate: " + ("FAIL" if failures else "thresholds met") + " ===")
        for failure in failures:
            print(f"  ! {failure}")
    return int(has_failures(report) or bool(failures))


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def finish_with_ragas(report: dict[str, Any], report_path: Path, judge_provider: str) -> None:
    """Adds ragas scores to a saved report and writes the dashboard's results file."""
    print("\nRunning ragas...")
    rows = report["quality_rows"]
    dashboard_rows = add_ragas_scores(rows, judge_provider)
    report["quality"] = summarize_quality(rows)
    _write_json(report_path, report)
    if dashboard_rows:
        _write_json(report_path.with_name(f"results_{report['ran_at']}.json"), dashboard_rows)


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main() -> int:
    # Questions include non-ASCII text; a cp1252 Windows console would crash on it.
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", choices=["all", "router", "quality", "security"], default="all")
    parser.add_argument("--dataset", choices=[*QA_DATASETS, FEEDBACK_DATASET], default="dev", help="Quality suite: which cases")
    parser.add_argument("--tenant", help="The organization whose cases --dataset feedback runs")
    parser.add_argument("--category", help="Quality suite: only this category, e.g. unanswerable")
    parser.add_argument("--limit", type=_positive_int, help="Quality suite: only the first N cases")
    parser.add_argument("--skip-ragas", action="store_true", help="Skip ragas, the slowest and costliest part")
    parser.add_argument("--ragas-from", type=Path, help="Only add ragas scores to this saved report_*.json")
    parser.add_argument("--concurrency", type=_positive_int, default=4, help="Cases in flight at once")
    parser.add_argument(
        "--max-per-minute",
        type=_positive_int,
        help="Cap on case starts; each makes one rerank call (a Cohere trial key allows 10 a minute)",
    )
    parser.add_argument("--label", default="", help="Tag for this run, e.g. the setting under test")
    parser.add_argument(
        "--judge-provider",
        choices=["openai", "bedrock", "anthropic"],
        default="openai",
        help="Keep it the same across runs you compare",
    )
    parser.add_argument("--gate", action="store_true", help="Exit 1 if a score breaks eval/thresholds.json")
    parser.add_argument("--check-report", type=Path, help="Only gate this saved report_*.json; no model calls")
    args = parser.parse_args()
    if args.gate and (args.suite in ("router", "security") or args.category or args.limit):
        parser.error("--gate needs the whole quality suite: drop --category/--limit, use --suite quality or all")
    if (args.dataset == FEEDBACK_DATASET) != bool(args.tenant):
        parser.error("--dataset feedback and --tenant go together")
    if args.dataset == FEEDBACK_DATASET and args.suite != "quality":
        parser.error("--dataset feedback needs --suite quality")
    if args.check_report:
        report = json.loads(args.check_report.read_text(encoding="utf-8"))
        print_report(report)
        return exit_code(report, gate=True)
    if args.ragas_from:
        report = json.loads(args.ragas_from.read_text(encoding="utf-8"))
        # The judge that scored the other metrics must score these too.
        finish_with_ragas(report, args.ragas_from, report["config"]["judge_provider"])
        print_report(report)
        return exit_code(report, args.gate)
    suites = {"router", "quality", "security"} if args.suite == "all" else {args.suite}

    report: dict[str, Any] = {}
    if "router" in suites:
        report["router"] = evaluate_router()
    if suites == {"router"}:
        print_report(report)
        return int(has_failures(report))

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = PRIVATE_DIR if args.dataset == FEEDBACK_DATASET else EVAL_DIR
    report_dir.mkdir(exist_ok=True)
    report_path = report_dir / f"report_{timestamp}.json"
    report = {"ran_at": timestamp, "config": run_config(args), **report}
    quality_rows, security_rows = asyncio.run(run_cases(suites, args))
    if security_rows:
        statuses = [row["status"] for row in security_rows]
        report["security"] = {"counts": {s: statuses.count(s) for s in dict.fromkeys(statuses)}}
        report["security_rows"] = security_rows
    if quality_rows:
        report["quality"] = summarize_quality(quality_rows)
        report["quality_rows"] = quality_rows
    # Saved before ragas so a ragas crash can't lose the results already paid for.
    _write_json(report_path, report)

    if quality_rows and not args.skip_ragas:
        finish_with_ragas(report, report_path, args.judge_provider)

    print_report(report)
    print(f"\nSaved {report_path}")
    return exit_code(report, args.gate)


if __name__ == "__main__":
    sys.exit(main())
