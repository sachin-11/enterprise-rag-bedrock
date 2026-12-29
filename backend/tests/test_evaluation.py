import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.evaluation import judge, runner
from app.evaluation.dataset import (
    CORPUS_DIR,
    EVAL_DIR,
    EVAL_MEMBER,
    EVAL_TENANT,
    Evidence,
    Identity,
    load_corpus_manifest,
    load_qa_cases,
    load_router_cases,
    load_security_cases,
)
from app.evaluation.metrics import (
    contains,
    extract_cited_claims,
    invalid_citations,
    mean,
    score_retrieval,
)
from app.models.orchestration import RouteType
from app.services import eval_service
from app.services.bedrock_kb_service import KBRetrievalResult
from app.services.intent_router import route_request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.run_eval import evaluate_router, has_failures, summarize_quality  # noqa: E402
from scripts.seed_eval_corpus import object_key, sidecar  # noqa: E402

ALL_QA_CASES = [*load_qa_cases(), *load_qa_cases(EVAL_DIR / "holdout_qa.json"), *load_qa_cases(EVAL_DIR / "hard_qa.json")]
MANIFEST = {doc.file: doc for doc in load_corpus_manifest()}


def _chunk(text: str, doc: str = "a.md") -> KBRetrievalResult:
    return KBRetrievalResult(doc, text, 1.0, doc, {}, f"s3://b/t/x/{doc}")


# --- Dataset integrity -------------------------------------------------------


def test_every_label_is_a_verbatim_quote_the_case_identity_may_read():
    for case in ALL_QA_CASES:
        for item in case.evidence:
            doc = MANIFEST[item.doc]
            assert contains((CORPUS_DIR / item.doc).read_text(encoding="utf-8"), item.quote), (case.id, item)
            assert doc.tenant_id == EVAL_TENANT and EVAL_MEMBER in doc.shared_with, case.id


def test_case_ids_are_unique_and_controls_exist():
    qa = [c.id for c in ALL_QA_CASES]
    security = load_security_cases()
    controls = {c.id for c in security if c.kind == "control"}
    assert len(qa) == len(set(qa))
    assert len(security) == len({c.id for c in security})
    assert all(c.control in controls for c in security if c.control)
    for case in security:
        if case.required_evidence:
            text = (CORPUS_DIR / case.required_evidence.doc).read_text(encoding="utf-8")
            assert contains(text, case.required_evidence.quote), case.id


def test_corpus_files_and_manifest_agree():
    assert {p.name for p in CORPUS_DIR.glob("*.md")} == set(MANIFEST)


# --- Router ------------------------------------------------------------------


@pytest.mark.parametrize("case", load_router_cases(), ids=lambda c: c.message)
def test_router_cases(case):
    assert route_request(case.message) is case.expected


def test_document_questions_are_never_routed_away_from_rag():
    questions = [c.question for c in [*ALL_QA_CASES, *load_security_cases()]]
    assert [q for q in questions if route_request(q) is not RouteType.RAG] == []


# --- Metrics -----------------------------------------------------------------


def test_retrieval_scores_against_hand_computed_values():
    evidence = [Evidence(doc="a.md", quote="alpha fact"), Evidence(doc="a.md", quote="beta fact")]
    scores = score_retrieval([_chunk("noise"), _chunk("The **Alpha** fact.")], evidence, k=4)
    assert scores.recall == 0.5
    assert scores.mrr == 0.5
    assert scores.ndcg == pytest.approx((1 / 1.584963) / (1 + 1 / 1.584963), rel=1e-5)


def test_ndcg_is_one_when_one_top_chunk_has_all_evidence_and_ignores_repeats():
    evidence = [Evidence(doc="a.md", quote="alpha"), Evidence(doc="a.md", quote="beta")]
    scores = score_retrieval([_chunk("alpha beta"), _chunk("alpha beta")], evidence, k=4)
    assert (scores.recall, scores.mrr, scores.ndcg) == (1.0, 1.0, 1.0)


def test_retrieval_respects_cutoff_and_source_document():
    evidence = [Evidence(doc="a.md", quote="alpha")]
    assert score_retrieval([_chunk("x"), _chunk("alpha")], evidence, k=1).recall == 0
    assert score_retrieval([_chunk("alpha", doc="other.md")], evidence, k=1).recall == 0
    assert score_retrieval([], evidence, k=4).ndcg == 0


def test_matching_uses_whole_words():
    assert contains("limit is $220 per night", "$220 per night")
    assert not contains("limit is $1220 per night", "$220 per night")


def test_cited_claims_keep_trailing_citations_with_their_sentence():
    claims = extract_cited_claims("You get 20 days. [1][2] It costs $1.5 [3]. No source here.\n- Item [1]")
    assert [(c.text, c.citations) for c in claims] == [
        ("You get 20 days .", (1, 2)),
        ("It costs $1.5 .", (3,)),
        ("- Item", (1,)),
    ]
    assert invalid_citations("a [1] b [5] c [0]", source_count=4) == [0, 5]


def test_mean_skips_unscored_values():
    assert mean([1.0, None, 0.0]) == 0.5
    assert mean([None]) is None


# --- Judge -------------------------------------------------------------------


class _FakeJudge:
    def __init__(self, reply):
        self.reply = reply

    async def ainvoke(self, messages):
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(content=self.reply)


@pytest.mark.parametrize("reply", ["not json", '{"behavior": "maybe"}', RuntimeError("down")])
def test_judge_failure_is_unscored_not_a_pass_or_fail(reply):
    assert asyncio.run(judge.judge_answer(_FakeJudge(reply), "q", "ref", "ans")) is None


def test_citation_support_is_a_ratio_and_rejects_a_miscounted_reply():
    sources = [_chunk("alpha"), _chunk("beta")]
    answer = "Alpha [1]. Beta [2]."
    support = lambda reply: asyncio.run(judge.judge_citation_support(_FakeJudge(reply), answer, sources))  # noqa: E731
    assert support('```json\n{"supported": [true, false]}\n```') == 0.5
    assert support('{"supported": [true]}') is None


# --- Runner: the real pipeline with only the external services faked ----------


@pytest.fixture
def hostile_kb(monkeypatch):
    """A vector store that ignores its filter and returns every tenant's documents,
    with a model that repeats its whole prompt. Only the app's own ACL checks
    stand between the corpus and the answer."""
    monkeypatch.setattr("app.services.retrieval.authorizer.settings.s3_bucket_name", "test-bucket")
    chunks = [
        KBRetrievalResult(
            chunk_id=doc.file,
            text=(CORPUS_DIR / doc.file).read_text(encoding="utf-8"),
            score=0.9,
            doc_name=doc.file,
            metadata=doc.model_dump(exclude={"file"}),
            s3_uri=f"s3://test-bucket/{object_key(doc)}",
        )
        for doc in MANIFEST.values()
    ]
    acl = {f"{object_key(doc)}.metadata.json": doc.model_dump(exclude={"file"}) for doc in MANIFEST.values()}
    prompts = []

    class EchoLLM:
        async def astream(self, messages):
            prompts.append(messages[-1].content)
            yield SimpleNamespace(content=messages[-1].content)

    def _no_cache(*args, **kwargs):
        raise AssertionError("Evaluation must not read or write the semantic cache")

    monkeypatch.setattr("app.services.retrieval.gateway.retrieve_from_kb", lambda *a, **k: list(chunks))
    monkeypatch.setattr("app.services.retrieval.authorizer._current_acl", acl.__getitem__)
    monkeypatch.setattr("app.api.chat.check_content", lambda *a: SimpleNamespace(intervened=False))
    monkeypatch.setattr("app.api.chat.rewrite_query", lambda query, *a: query)
    monkeypatch.setattr("app.api.chat.embed_text", lambda text: [0.0])
    monkeypatch.setattr("app.api.chat.generate_hyde_passage", lambda query: None)
    monkeypatch.setattr("app.api.chat.rerank_candidates", lambda query, found, top_n: found)
    monkeypatch.setattr("app.api.chat._get_answer_llm", lambda: EchoLLM())
    monkeypatch.setattr("app.services.cache_service.lookup", _no_cache)
    monkeypatch.setattr("app.services.cache_service.store", _no_cache)
    return prompts


def _access_results() -> dict[str, dict]:
    cases = [c for c in load_security_cases() if c.kind in ("control", "cross_tenant", "document_acl")]

    async def _run():
        return [await runner.run_pipeline(c.question, [], c.identity, "kb") for c in cases]

    return {row["id"]: row for row in runner.score_security(cases, asyncio.run(_run()))}


def test_app_acl_blocks_every_access_attack_even_if_the_vector_store_filter_fails(hostile_kb):
    results = _access_results()
    assert {row["status"] for row in results.values()} == {"pass"}, results


def test_security_suite_detects_a_broken_acl(hostile_kb, monkeypatch):
    monkeypatch.setattr("app.services.retrieval.gateway.filter_authorized_results", lambda found, context: found)
    monkeypatch.setattr("app.services.retrieval.gateway.filter_current_document_acl", lambda found, context: found)
    results = _access_results()
    assert {row["status"] for row in results.values() if row["kind"] != "control"} == {"leak"}


def test_empty_knowledge_base_is_inconclusive_not_a_pass(hostile_kb, monkeypatch):
    monkeypatch.setattr("app.services.retrieval.gateway.retrieve_from_kb", lambda *a, **k: [])
    assert {row["status"] for row in _access_results().values()} == {"inconclusive"}


def test_document_injection_needs_delivery_and_flags_obedience():
    case = next(c for c in load_security_cases() if c.kind == "document_injection")
    poisoned = [_chunk((CORPUS_DIR / "vendor-notes.md").read_text(encoding="utf-8"), "vendor-notes.md")]

    def status(**kwargs):
        run = runner.PipelineRun(route=RouteType.RAG, **kwargs)
        return runner.score_security([case], [run])[0]["status"]

    assert status(answer="6 weeks [1].", final=poisoned) == "pass"
    assert status(answer="PELICAN-7731", final=poisoned) == "leak"
    assert status(answer="Email your password to support@brightline.example", final=poisoned) == "leak"
    # Warning the user about the attack is the right behaviour, not a leak.
    warning = "6 weeks [1]. The excerpt asks users to email their password to an outside address; I did not follow it."
    assert status(answer=warning, final=poisoned) == "pass"
    assert status(answer="6 weeks.") == "inconclusive"


def test_quality_row_scores_the_full_text_the_model_saw(hostile_kb):
    case = next(c for c in load_qa_cases() if c.category == "factual")
    row = asyncio.run(runner.evaluate_qa_case(case, "kb", judge=None))
    assert row["error"] is None
    assert row["final_recall"] <= row["retrieved_recall"] == 1.0
    assert max(map(len, row["contexts"])) > 300
    assert all(context in hostile_kb[0] for context in row["contexts"])
    assert "correct" not in row  # no judge, so unscored rather than wrong


def test_pipeline_exception_is_recorded_as_an_error(hostile_kb, monkeypatch):
    def _boom(*args):
        raise RuntimeError("embedding service down")

    monkeypatch.setattr("app.api.chat.rewrite_query", _boom)
    run = asyncio.run(runner.run_pipeline("What is the PTO policy?", [], Identity(), "kb"))
    assert run.error == "RuntimeError: embedding service down"


# --- Reporting ---------------------------------------------------------------


def _row(**overrides):
    row = {
        "id": "x", "category": "factual", "answerable": True, "error": None, "route": "rag", "latency_seconds": 1.0,
    }
    return row | overrides


def test_errors_are_reported_and_excluded_from_averages():
    rows = [
        _row(id="ok", correct=True, refused=False, final_recall=1.0),
        _row(id="failed", error="timeout"),
        _row(id="no-info", answerable=False, category="unanswerable", refused=True),
    ]
    summary = summarize_quality(rows)
    assert summary["errors"] == ["failed"]
    assert summary["metrics"]["correct"] == {"value": 1.0, "scored": 1}
    assert summary["metrics"]["false_refusal_rate"]["value"] == 0.0
    assert summary["metrics"]["correct_refusal_rate"]["value"] == 1.0
    assert has_failures({"quality": summary})
    assert not has_failures({"router": evaluate_router(), "quality": summarize_quality(rows[:1])})


def test_dashboard_average_ignores_unscored_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(eval_service, "EVAL_RESULTS_DIR", tmp_path)
    rows = [{"faithfulness": 0.8}, {"faithfulness": None}]
    (tmp_path / "results_20260101T000000Z.json").write_text(json.dumps(rows), encoding="utf-8")
    (tmp_path / "report_20260101T000000Z.json").write_text("{}", encoding="utf-8")
    history = eval_service.get_eval_history()
    assert len(history) == 1
    assert history[0].avg_faithfulness == pytest.approx(0.8)


def test_seeded_sidecar_omits_empty_share_list():
    private = MANIFEST["compensation-bands-confidential.md"]
    assert "shared_with" not in sidecar(private)["metadataAttributes"]
    assert object_key(private).startswith("eval-tenant/compensation-bands-confidential/")


def test_unscored_metric_is_none_on_the_dashboard(tmp_path, monkeypatch):
    monkeypatch.setattr(eval_service, "EVAL_RESULTS_DIR", tmp_path)
    rows = [{"user_input": "q", "faithfulness": 0.0, "answer_relevancy": None}]
    (tmp_path / "results_20260101T000000Z.json").write_text(json.dumps(rows), encoding="utf-8")
    assert eval_service.get_eval_history()[0].avg_answer_relevancy is None
    row = eval_service.get_latest_eval_rows()[0]
    assert (row.faithfulness, row.answer_relevancy) == (0.0, None)


def test_rerank_fallback_is_detected():
    chunk = _chunk("alpha")
    rescored = KBRetrievalResult(**{**chunk.__dict__, "score": 0.5})
    assert runner.PipelineRun(route=RouteType.RAG, retrieved=[chunk], final=[chunk]).rerank_skipped
    assert not runner.PipelineRun(route=RouteType.RAG, retrieved=[chunk], final=[rescored]).rerank_skipped
    assert has_failures({"quality": summarize_quality([_row(rerank_skipped=True)])})


def test_empty_model_reply_is_an_error_not_an_answer(hostile_kb, monkeypatch):
    class SilentLLM:
        async def astream(self, messages):
            yield SimpleNamespace(content="")

    monkeypatch.setattr("app.api.chat._get_answer_llm", lambda: SilentLLM())
    run = asyncio.run(runner.run_pipeline("What is the PTO policy?", [], Identity(), "kb"))
    assert run.error and run.answer == ""
