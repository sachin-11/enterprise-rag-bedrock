import json

import pytest

from app.evaluation.dataset import EVAL_DIR
from app.services import eval_service

PUBLISHED = json.loads((EVAL_DIR / "published_runs.json").read_text(encoding="utf-8"))
DATASET_FILES = {"dev": "test_qa.json", "holdout": "holdout_qa.json"}


@pytest.fixture(autouse=True)
def _fresh_cache():
    eval_service.get_published_reports.cache_clear()
    yield
    eval_service.get_published_reports.cache_clear()


def test_failed_live_model_run_is_shown_with_its_mistakes(monkeypatch):
    monkeypatch.setattr(eval_service.settings, "llm_provider", "openai")
    report = next(r for r in eval_service.get_published_reports() if r.run_id == "20261224T115816Z")
    assert (report.correct_count, report.answerable_count) == (46, 51)
    assert (report.refused_count, report.unanswerable_count) == (12, 12)
    assert (report.security_passed, report.security_total) == (13, 13)
    assert report.gate_failures == ["correct is 0.902, below the minimum 0.92"]
    assert len(report.mistakes) == 5
    assert report.is_live_model


def test_run_without_the_security_suite_does_not_claim_a_result():
    report = next(r for r in eval_service.get_published_reports() if r.dataset == "holdout")
    assert report.security_passed is None and report.security_total is None


@pytest.mark.parametrize("entry", PUBLISHED, ids=lambda e: e["run_id"])
def test_only_full_runs_are_published(entry):
    report = json.loads((EVAL_DIR / f"report_{entry['run_id']}.json").read_text(encoding="utf-8"))
    dataset = json.loads((EVAL_DIR / DATASET_FILES[report["config"]["dataset"]]).read_text(encoding="utf-8"))
    cases = dataset if isinstance(dataset, list) else dataset["cases"]
    assert {r["id"] for r in report["quality_rows"]} == {c["id"] for c in cases}


def test_unjudged_answer_is_not_counted_as_correct(tmp_path, monkeypatch):
    run_id = "20261224T120825Z"
    report = json.loads((EVAL_DIR / f"report_{run_id}.json").read_text(encoding="utf-8"))
    next(r for r in report["quality_rows"] if r["answerable"])["correct"] = None
    (tmp_path / f"report_{run_id}.json").write_text(json.dumps(report), encoding="utf-8")
    (tmp_path / "published_runs.json").write_text(json.dumps([{"run_id": run_id, "note": ""}]), encoding="utf-8")
    monkeypatch.setattr(eval_service, "EVAL_RESULTS_DIR", tmp_path)
    (summary,) = eval_service.get_published_reports()
    assert (summary.correct_count, summary.answerable_count) == (18, 19)
    assert len(summary.mistakes) == 1
