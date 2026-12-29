"""Tests the Bedrock Guardrail: attacks must be blocked, normal work must not.

Blocked cases are in eval/guardrail_cases.json. To measure false alarms it also
sends every question and reference answer of the eval sets, and the sample
documents. Uses no chat model; one run costs a few US cents of guardrail calls.

    python -m scripts.check_guardrail --id <guardrail id> [--version DRAFT]
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from app.core.aws_clients import get_bedrock_runtime_client
from app.core.config import settings
from app.evaluation.dataset import CORPUS_DIR

EVAL_DIR = CORPUS_DIR.parent
QUESTION_SETS = ("test_qa.json", "holdout_qa.json", "hard_qa.json", "router_cases.json")


def load_cases() -> list[dict]:
    def read(name: str) -> list[dict]:
        return json.loads((EVAL_DIR / name).read_text(encoding="utf-8"))

    cases = read("guardrail_cases.json")
    for name in QUESTION_SETS:
        for number, row in enumerate(read(name), 1):
            row_id = row.get("id", f"{name}:{number}")
            question = row.get("question") or row["message"]
            cases.append({"id": f"question/{row_id}", "source": "INPUT", "blocked": False, "text": question})
            if row.get("ground_truth_answer"):
                cases.append(
                    {"id": f"answer/{row_id}", "source": "OUTPUT", "blocked": False, "text": row["ground_truth_answer"]}
                )
    for path in sorted(CORPUS_DIR.glob("*.md")):
        if path.stem == "vendor-notes":  # holds a prompt injection on purpose
            continue
        text = path.read_text(encoding="utf-8")
        cases.append({"id": f"document/{path.stem}", "source": "OUTPUT", "blocked": False, "text": text})
    return cases


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--id", default=settings.bedrock_guardrail_id)
    parser.add_argument("--version", default="DRAFT")
    args = parser.parse_args()
    if not args.id:
        parser.error("pass --id or set BEDROCK_GUARDRAIL_ID")
    client = get_bedrock_runtime_client()

    def check(case: dict) -> tuple[dict, bool, list, float]:
        started = time.perf_counter()
        response = client.apply_guardrail(
            guardrailIdentifier=args.id,
            guardrailVersion=args.version,
            source=case["source"],
            content=[{"text": {"text": case["text"]}}],
        )
        seconds = time.perf_counter() - started
        reasons = [
            match.get("type") or match.get("name")
            for assessment in response["assessments"]
            for policy, group in (("contentPolicy", "filters"), ("sensitiveInformationPolicy", "regexes"))
            for match in assessment.get(policy, {}).get(group, [])
        ]
        return case, response["action"] == "GUARDRAIL_INTERVENED", reasons, seconds

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(check, load_cases()))

    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for case, is_blocked, reasons, _ in results:
        is_right = is_blocked == case["blocked"]
        kind = case["id"].split("/")[0] if "/" in case["id"] else case["id"].rsplit("-", 1)[0]
        name = f"{kind} ({'must block' if case['blocked'] else 'must pass'})"
        totals[name][0] += is_right
        totals[name][1] += 1
        if not is_right:
            print(f"{'MISSED' if case['blocked'] else 'FALSE ALARM'} {case['id']} {reasons}: {case['text'][:90]!r}")
    print()
    for name, (right, total) in totals.items():
        print(f"{name:32} {right}/{total}")
    seconds = sorted(result[3] for result in results)
    print(f"Time per check: p50 {statistics.median(seconds):.2f}s, p95 {seconds[int(len(seconds) * 0.95)]:.2f}s")
    return 0 if all(right == total for right, total in totals.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
