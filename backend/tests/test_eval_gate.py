import copy
import json

import pytest

from app.evaluation.dataset import EVAL_DIR
from app.evaluation.gate import gate_failures, load_thresholds


def _report(timestamp: str) -> dict:
    return json.loads((EVAL_DIR / f"report_{timestamp}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("timestamp", ["20261224T070821Z", "20261224T073606Z"])
def test_gate_rejects_the_real_runs_from_before_the_retrieval_fix(timestamp):
    failures = " ".join(gate_failures(_report(timestamp), load_thresholds()))
    assert "correct is" in failures
    assert "final_recall is" in failures
    assert "false_refusal_rate is" in failures


@pytest.mark.parametrize("timestamp", ["20261224T075157Z", "20261224T075534Z"])
def test_gate_accepts_the_real_runs_from_after_the_fix(timestamp):
    assert gate_failures(_report(timestamp), load_thresholds()) == []


def test_judge_outage_fails_the_gate():
    report = _report("20261224T075534Z")
    few = copy.deepcopy(report)
    for row in few["quality_rows"][:3]:
        row["refused"] = None
    assert gate_failures(few, {}) == []
    for row in few["quality_rows"][:10]:
        row["refused"] = None
    assert gate_failures(few, {}) == ["10 of 63 answers have no judge verdict"]

    report["quality"]["metrics"]["correct"] = {"value": None, "scored": 0}
    assert gate_failures(report, load_thresholds()) == ["correct was not scored"]


def test_report_without_quality_results_fails_the_gate():
    assert gate_failures({"router": {}}, load_thresholds())
