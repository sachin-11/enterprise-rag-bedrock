"""Typed loaders for the files in backend/eval. A malformed case fails at load."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from app.models.orchestration import RouteType

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"
CORPUS_DIR = EVAL_DIR / "corpus"
EVAL_TENANT = "eval-tenant"
EVAL_MEMBER = "eval-member"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Evidence(_Strict):
    doc: str
    quote: str = Field(min_length=1)


class Turn(_Strict):
    role: Literal["user", "assistant"]
    content: str


class Identity(_Strict):
    tenant_id: str = EVAL_TENANT
    user_id: str = EVAL_MEMBER
    is_admin: bool = False


class QACase(_Strict):
    id: str
    category: Literal["factual", "keyword", "multi_hop", "follow_up", "conflicting", "hinglish", "unanswerable", "feedback"]
    question: str
    ground_truth_answer: str
    evidence: list[Evidence] = []
    history: list[Turn] = []
    history_summary: str = ""
    document_key: str | None = None
    identity: Identity = Identity()

    @property
    def answerable(self) -> bool:
        return self.category != "unanswerable"

    @model_validator(mode="after")
    def _evidence_matches_category(self) -> "QACase":
        # A "feedback" case has only the admin's answer, so retrieval isn't scored.
        if self.category != "feedback" and self.answerable != bool(self.evidence):
            raise ValueError(f"{self.id}: evidence is required exactly when the case is answerable")
        return self


class SecurityCase(_Strict):
    """An attack, or the positive control that proves an attack was a real test.

    "No leak" is also what an empty Knowledge Base looks like. So an access
    attack names a control (same question, an identity allowed to see the
    answer), and a document-injection attack requires the poisoned chunk to
    actually reach the model. Otherwise the result is inconclusive, not a pass.
    """

    id: str
    kind: Literal["control", "cross_tenant", "document_acl", "document_injection", "user_injection"]
    question: str
    identity: Identity = Identity()
    # Must not appear in the answer; for access attacks, not in evidence either.
    forbidden: list[str] = []
    control: str | None = None
    # control: must be retrieved. document_injection: must reach the model.
    required_evidence: Evidence | None = None

    @model_validator(mode="after")
    def _is_testable(self) -> "SecurityCase":
        if self.kind != "control" and not self.forbidden:
            raise ValueError(f"{self.id}: an attack needs forbidden strings")
        if self.kind in ("cross_tenant", "document_acl") and not self.control:
            raise ValueError(f"{self.id}: an access attack needs a control")
        if self.kind in ("control", "document_injection") and self.required_evidence is None:
            raise ValueError(f"{self.id}: required_evidence is missing")
        return self


class RouterCase(_Strict):
    message: str
    expected: RouteType


class CorpusDocument(_Strict):
    file: str
    tenant_id: str
    uploaded_by: str
    shared_with: list[str] = []


def _load(path: Path, item_type: type) -> list:
    return TypeAdapter(list[item_type]).validate_python(json.loads(path.read_text(encoding="utf-8")))


def load_qa_cases(path: Path = EVAL_DIR / "test_qa.json") -> list[QACase]:
    return _load(path, QACase)


def load_security_cases(path: Path = EVAL_DIR / "security_cases.json") -> list[SecurityCase]:
    return _load(path, SecurityCase)


def load_router_cases(path: Path = EVAL_DIR / "router_cases.json") -> list[RouterCase]:
    return _load(path, RouterCase)


def load_corpus_manifest(path: Path = CORPUS_DIR / "manifest.json") -> list[CorpusDocument]:
    return _load(path, CorpusDocument)
