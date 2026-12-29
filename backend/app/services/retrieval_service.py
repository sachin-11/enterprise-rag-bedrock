"""Hybrid retrieval: dense + sparse OpenSearch search, RRF fusion, Cohere or Bedrock rerank.

Expects an OpenSearch index with at least these fields per document:
  - `embedding`  (knn_vector) — used by retrieve_dense
  - `text`       (text)       — used by retrieve_sparse (BM25) and as the
                                 rerank candidate document
  - `tenant_id`  (keyword)    — used to scope every query to one tenant

Index creation/mapping is out of scope here; this module only queries.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any, TypeVar

import cohere
from langchain_openai import OpenAIEmbeddings
from langsmith import traceable

from app.core.aws_clients import get_bedrock_rerank_client, get_opensearch_client
from app.core.config import settings

logger = logging.getLogger(__name__)

# Single source of truth for the embedding model: retrieve_dense's knn query
# and whatever writes `embedding` into the index (see ingestion_service.py)
# must use the same model/dimension or vector search silently degrades.
EMBEDDING_MODEL_ID = "text-embedding-3-small"
OPENAI_EMBEDDING_DIMENSION = 1536

if settings.embedding_provider == "bedrock":
    EMBEDDING_DIMENSION = settings.bedrock_embedding_dimension
    # Different dimension from the OpenAI index, so it must be a different
    # index — a knn_vector mapping can't change dimension in place.
    DEFAULT_INDEX_NAME = f"documents-titan-v2-{EMBEDDING_DIMENSION}"
else:
    EMBEDDING_DIMENSION = OPENAI_EMBEDDING_DIMENSION
    DEFAULT_INDEX_NAME = "documents"
EMBEDDING_FIELD = "embedding"
TEXT_FIELD = "text"
TENANT_ID_FIELD = "tenant_id"
COHERE_RERANK_MODEL = "rerank-v3.5"


@dataclass
class RetrievalResult:
    doc_id: str
    score: float
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


# Reranking normally takes under a second. The SDK's own defaults are a 300 s
# timeout and two retries that can each sleep up to 60 s, all while the user waits.
RERANK_TIMEOUT_SECONDS = 3


@lru_cache
def _get_cohere_client() -> cohere.Client:
    return cohere.Client(api_key=settings.cohere_api_key)


@lru_cache
def _get_embeddings_client(fail_fast: bool = False):
    if settings.embedding_provider == "bedrock":
        from langchain_aws import BedrockEmbeddings

        from app.core.aws_clients import get_bedrock_runtime_client

        # normalize=True so cosine/inner-product behave the same as with the
        # unit-length OpenAI vectors the cache threshold was measured on.
        return BedrockEmbeddings(
            client=get_bedrock_runtime_client(),
            model_id=settings.bedrock_embedding_model_id,
            model_kwargs={"dimensions": EMBEDDING_DIMENSION, "normalize": True},
        )
    limits = {"timeout": 3, "max_retries": 0} if fail_fast else {}
    return OpenAIEmbeddings(api_key=settings.openai_api_key, model=EMBEDDING_MODEL_ID, **limits)


def embed_text(text: str) -> list[float]:
    """For the answer cache, which is optional: gives up fast rather than keep the user waiting."""
    return _get_embeddings_client(fail_fast=True).embed_query(text)


def embed_texts(texts: list[str]) -> list[list[float]]:
    return _get_embeddings_client().embed_documents(texts)


def ensure_index_exists(index_name: str = DEFAULT_INDEX_NAME) -> None:
    """Create `index_name` with the k-NN mapping this module expects, if it doesn't exist yet."""
    client = get_opensearch_client()
    if client.indices.exists(index=index_name):
        return

    client.indices.create(
        index=index_name,
        body={
            "settings": {"index": {"knn": True}},
            "mappings": {
                "properties": {
                    EMBEDDING_FIELD: {
                        "type": "knn_vector",
                        "dimension": EMBEDDING_DIMENSION,
                        "method": {"name": "hnsw", "space_type": "cosinesimil", "engine": "nmslib"},
                    },
                    TEXT_FIELD: {"type": "text"},
                    TENANT_ID_FIELD: {"type": "keyword"},
                    "document_id": {"type": "keyword"},
                    "doc_name": {"type": "keyword"},
                    "chunk_id": {"type": "keyword"},
                    "char_start": {"type": "integer"},
                    "char_end": {"type": "integer"},
                    "section_heading": {"type": "keyword"},
                }
            },
        },
    )


def _parse_hits(response: dict) -> list[RetrievalResult]:
    hits = response.get("hits", {}).get("hits", [])
    return [
        RetrievalResult(
            doc_id=hit["_id"],
            score=hit.get("_score") or 0.0,
            text=hit.get("_source", {}).get(TEXT_FIELD, ""),
            metadata=hit.get("_source", {}),
        )
        for hit in hits
    ]


def retrieve_dense(
    query_embedding: list[float],
    tenant_id: str,
    top_k: int = 20,
    index_name: str = DEFAULT_INDEX_NAME,
) -> list[RetrievalResult]:
    """k-NN vector search over `index_name`, scoped to tenant_id."""
    client = get_opensearch_client()
    body = {
        "size": top_k,
        "query": {
            "bool": {
                "must": [{"knn": {EMBEDDING_FIELD: {"vector": query_embedding, "k": top_k}}}],
                "filter": [{"term": {TENANT_ID_FIELD: tenant_id}}],
            }
        },
    }
    response = client.search(index=index_name, body=body)
    return _parse_hits(response)


def retrieve_sparse(
    query_text: str,
    tenant_id: str,
    top_k: int = 20,
    index_name: str = DEFAULT_INDEX_NAME,
) -> list[RetrievalResult]:
    """BM25 keyword search (match query) over `index_name`, scoped to tenant_id."""
    client = get_opensearch_client()
    body = {
        "size": top_k,
        "query": {
            "bool": {
                "must": [{"match": {TEXT_FIELD: query_text}}],
                "filter": [{"term": {TENANT_ID_FIELD: tenant_id}}],
            }
        },
    }
    response = client.search(index=index_name, body=body)
    return _parse_hits(response)


def reciprocal_rank_fusion(
    dense_results: list[RetrievalResult],
    sparse_results: list[RetrievalResult],
    k: int = 60,
) -> list[RetrievalResult]:
    """Merge two ranked result lists with Reciprocal Rank Fusion (RRF).

    For each ranked list, a document at 1-based rank r contributes a score
    of 1 / (k + r). A document's final RRF score is the sum of that term
    over every list it appears in — so a document ranked highly in both
    dense and sparse search outranks one that only did well in one of them.

        RRF(d) = sum over lists L containing d of  1 / (k + rank_L(d))

    k dampens the impact of any single rank (without it, rank 1 vs rank 2
    would differ by 2x; with k=60 that gap shrinks to ~1.6%), which keeps a
    single list's #1 result from automatically dominating the fused order.
    k=60 is the default from the original RRF paper (Cormack et al., 2009)
    and is a common default in hybrid search.

    Documents present in both lists get their `text`/`metadata` from the
    dense result (arbitrary but deterministic — the two copies describe the
    same document). The returned `score` is the fused RRF score, not either
    original OpenSearch score.
    """
    rrf_scores: dict[str, float] = {}
    representative: dict[str, RetrievalResult] = {}

    for ranked_list in (dense_results, sparse_results):
        for rank, result in enumerate(ranked_list, start=1):
            rrf_scores[result.doc_id] = rrf_scores.get(result.doc_id, 0.0) + 1.0 / (k + rank)
            representative.setdefault(result.doc_id, result)

    fused = [replace(representative[doc_id], score=score) for doc_id, score in rrf_scores.items()]
    fused.sort(key=lambda r: r.score, reverse=True)
    return fused


RerankCandidate = TypeVar("RerankCandidate")


@traceable(name="rerank_with_cohere", run_type="tool")
def rerank_with_cohere(
    query: str,
    candidates: list[RerankCandidate],
    top_n: int = 5,
) -> list[RerankCandidate]:
    """Rerank `candidates` against `query` with the Cohere Rerank API.

    Works with any dataclass exposing `.text` (read) and `.score` (rewritten
    via `dataclasses.replace`) — both RetrievalResult (OpenSearch) and
    KBRetrievalResult (Bedrock KB, see bedrock_kb_service.py) qualify.

    Falls back to the first `top_n` candidates in their existing order if
    the Cohere call fails or is too slow, so a reranker outage degrades quality rather
    than breaking retrieval entirely.
    """
    if not candidates:
        return []

    client = _get_cohere_client()
    try:
        response = client.rerank(
            model=COHERE_RERANK_MODEL,
            query=query,
            documents=[c.text for c in candidates],
            top_n=min(top_n, len(candidates)),
            request_options={"timeout_in_seconds": RERANK_TIMEOUT_SECONDS, "max_retries": 0},
        )
    except Exception as exc:  # Cohere SDK / network errors: degrade, don't break retrieval.
        logger.warning("Cohere rerank failed, falling back to fusion order: %s", exc)
        return candidates[:top_n]

    return [replace(candidates[result.index], score=result.relevance_score) for result in response.results]


@traceable(name="rerank_with_bedrock", run_type="tool")
def rerank_with_bedrock(
    query: str,
    candidates: list[RerankCandidate],
    top_n: int = 5,
) -> list[RerankCandidate]:
    """Rerank `candidates` against `query` with the Bedrock Rerank API.

    Same contract as rerank_with_cohere: any dataclass with `.text`/`.score`,
    and a fallback to the first `top_n` candidates if the call fails.
    """
    if not candidates:
        return []

    model_arn = (
        f"arn:aws:bedrock:{settings.bedrock_rerank_region or settings.aws_region}"
        f"::foundation-model/{settings.bedrock_rerank_model_id}"
    )
    try:
        response = get_bedrock_rerank_client().rerank(
            queries=[{"type": "TEXT", "textQuery": {"text": query}}],
            sources=[
                {
                    "type": "INLINE",
                    "inlineDocumentSource": {"type": "TEXT", "textDocument": {"text": c.text}},
                }
                for c in candidates
            ],
            rerankingConfiguration={
                "type": "BEDROCK_RERANKING_MODEL",
                "bedrockRerankingConfiguration": {
                    "modelConfiguration": {"modelArn": model_arn},
                    "numberOfResults": min(top_n, len(candidates)),
                },
            },
        )
    except Exception as exc:  # boto/network errors: degrade, don't break retrieval.
        logger.warning("Bedrock rerank failed, falling back to fusion order: %s", exc)
        return candidates[:top_n]

    return [replace(candidates[item["index"]], score=item["relevanceScore"]) for item in response["results"]]


def rerank_candidates(
    query: str,
    candidates: list[RerankCandidate],
    top_n: int = 5,
) -> list[RerankCandidate]:
    """Rerank with the provider selected by RERANK_PROVIDER."""
    if settings.rerank_provider == "bedrock":
        return rerank_with_bedrock(query, candidates, top_n)
    return rerank_with_cohere(query, candidates, top_n)
