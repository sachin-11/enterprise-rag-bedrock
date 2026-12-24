"""Deterministic metrics: no model calls, so they are cheap and repeatable.

Retrieval labels are verbatim quotes from the source document rather than
chunk IDs, because chunk IDs change on every re-ingest or chunking change and
would invalidate the whole dataset.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.evaluation.dataset import Evidence
from app.services.bedrock_kb_service import KBRetrievalResult

_CITATION = re.compile(r"\[(\d+)\]")


def normalize(text: str) -> str:
    """Lowercase alphanumerics only, so markdown or PDF whitespace can't break a match."""
    return " ".join(re.findall(r"\w+", text.lower()))


def contains(haystack: str, needle: str) -> bool:
    return f" {normalize(needle)} " in f" {normalize(haystack)} "


def matches(chunk: KBRetrievalResult, evidence: Evidence) -> bool:
    return chunk.s3_uri.rsplit("/", 1)[-1] == evidence.doc and contains(chunk.text, evidence.quote)


@dataclass(frozen=True)
class RetrievalScores:
    recall: float
    mrr: float
    ndcg: float


def score_retrieval(chunks: Sequence[KBRetrievalResult], evidence: Sequence[Evidence], k: int) -> RetrievalScores:
    """Recall@k, MRR@k and NDCG@k over labelled evidence.

    Recall counts evidence items found, not chunks. For NDCG a chunk gains 1
    only if it adds evidence not seen at a higher rank, so overlapping chunks
    that repeat one quote are not rewarded twice.
    """
    if not evidence:
        raise ValueError("Retrieval metrics need at least one labelled evidence item.")
    found: set[int] = set()
    gain_ranks: list[int] = []
    for rank, chunk in enumerate(chunks[:k], start=1):
        new = {i for i, item in enumerate(evidence) if i not in found and matches(chunk, item)}
        if new:
            found |= new
            gain_ranks.append(rank)
    ideal_hits = min(k, len(gain_ranks) + len(evidence) - len(found))
    ideal = sum(1 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return RetrievalScores(
        recall=len(found) / len(evidence),
        mrr=1 / gain_ranks[0] if gain_ranks else 0.0,
        ndcg=sum(1 / math.log2(rank + 1) for rank in gain_ranks) / ideal,
    )


@dataclass(frozen=True)
class CitedClaim:
    text: str
    citations: tuple[int, ...]


def extract_cited_claims(answer: str) -> list[CitedClaim]:
    """Sentences (or list items) that carry at least one [n] citation."""
    # "Twenty days. [1]" -> "Twenty days [1]." keeps a trailing citation with its sentence.
    text = re.sub(r"([.!?])[ \t]*((?:\[\d+\][ \t]*)+)", lambda m: f" {m[2].strip()}{m[1]} ", answer)
    claims = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        numbers = tuple(dict.fromkeys(int(n) for n in _CITATION.findall(sentence)))
        if numbers:
            claims.append(CitedClaim(_CITATION.sub("", sentence).strip(), numbers))
    return claims


def invalid_citations(answer: str, source_count: int) -> list[int]:
    """Citation numbers that point at no source: always wrong, no judge needed."""
    return sorted({n for n in map(int, _CITATION.findall(answer)) if not 1 <= n <= source_count})


def mean(values: Sequence[float | bool | None]) -> float | None:
    """Mean of the scored values; None (unscored) is skipped, never treated as 0."""
    scored = [float(v) for v in values if v is not None]
    return sum(scored) / len(scored) if scored else None
