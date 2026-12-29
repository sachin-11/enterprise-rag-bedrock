"""Tests spreadsheet questions with the real fast model: is the SQL's result right?

Runs eval/table_cases.json against the files in eval/tables, without AWS. A case
with "expected": null is about a document, so no query may run. Makes one or more
paid model calls per case.

    python -m scripts.check_tables
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time

from app.evaluation.dataset import CORPUS_DIR
from app.services.table_question_service import plan_and_run
from app.services.table_service import QueryResult, read_workbook

EVAL_DIR = CORPUS_DIR.parent
PARALLEL_CASES = 5


def _is_in(expected: str | float, result: QueryResult) -> bool:
    cells = [cell for row in result.rows for cell in row if cell is not None]
    if isinstance(expected, str):
        return any(expected.casefold() in str(cell).casefold() for cell in cells)
    # "How much more" may be answered with either sign; averages may be rounded.
    numbers = [abs(cell) for cell in cells if isinstance(cell, (int, float))]
    return any(abs(number - abs(expected)) <= max(abs(expected) * 0.001, 0.01) for number in numbers)


async def main() -> int:
    files = sorted((EVAL_DIR / "tables").iterdir())
    workbooks = {f"d{i}": (path.name, read_workbook(path.name, path.read_bytes())) for i, path in enumerate(files, 1)}
    cases = json.loads((EVAL_DIR / "table_cases.json").read_text(encoding="utf-8"))
    slots = asyncio.Semaphore(PARALLEL_CASES)

    async def check(case: dict) -> tuple[bool, float]:
        async with slots:
            started = time.perf_counter()
            planned = await plan_and_run(case["question"], workbooks)
            seconds = time.perf_counter() - started
        if case["expected"] is None:
            is_right = planned is None
        else:
            is_right = planned is not None and all(_is_in(value, planned[1]) for value in case["expected"])
        print(f"{'ok   ' if is_right else 'WRONG'} {case['id']} {seconds:4.1f}s  {case['question']}")
        if not is_right:
            print(f"      expected {case['expected']}\n      got {planned}")
        return is_right, seconds

    results = await asyncio.gather(*map(check, cases))
    right = sum(is_right for is_right, _ in results)
    print(f"\n{right}/{len(results)} right, median {statistics.median(seconds for _, seconds in results):.1f}s")
    return 0 if right == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
