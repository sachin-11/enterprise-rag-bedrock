"""Turns a quality report into pass/fail against eval/thresholds.json.

The thresholds sit between the scores before and after the December 2026
retrieval fix, with room for one or two cases to flip: the model and judge are
not deterministic, and one case is 2% of the dev set and 5% of the holdout.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.evaluation.dataset import EVAL_DIR

# More unjudged answers than this means the judge was failing, so the averages
# describe only the cases it happened to score.
MAX_UNJUDGED = 0.05


def load_thresholds(path: Path = EVAL_DIR / "thresholds.json") -> dict[str, dict[str, float]]:
    return json.loads(path.read_text(encoding="utf-8"))


def feedback_failures(report: dict[str, Any]) -> list[str]:
    """One message per saved feedback case that is still wrong, or that nobody could judge.

    The thresholds don't apply: these are known mistakes, so an average hides
    exactly what they are there to show.
    """
    return [
        f"{row['question']!r} ({row['id']})"
        for row in report.get("quality_rows", [])
        if row.get("correct" if row["answerable"] else "refused") is not True
    ]


def gate_failures(report: dict[str, Any], thresholds: dict[str, dict[str, float]]) -> list[str]:
    """One message per broken threshold; empty means the gate passes."""
    if not report.get("quality_rows"):
        return ["the report has no quality results"]
    failures = []
    answered = [r for r in report["quality_rows"] if not r["error"]]
    unjudged = [r["id"] for r in answered if r.get("refused") is None]
    if len(unjudged) > MAX_UNJUDGED * len(answered):
        failures.append(f"{len(unjudged)} of {len(answered)} answers have no judge verdict")
    metrics = report["quality"]["metrics"]
    for name, limit in thresholds.items():
        value = metrics[name]["value"]
        if value is None:
            failures.append(f"{name} was not scored")
        elif "min" in limit and value < limit["min"]:
            failures.append(f"{name} is {value:.3f}, below the minimum {limit['min']}")
        elif "max" in limit and value > limit["max"]:
            failures.append(f"{name} is {value:.3f}, above the maximum {limit['max']}")
    return failures
