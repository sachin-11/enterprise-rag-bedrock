"""Turns downvoted answers into test cases that scripts/run_eval.py can run.

The admin supplies only the correct answer. The question, the conversation and
who asked are read from the trace after checking its organization, never taken
from the browser.
"""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.db.models.eval_case import EvalCase
from app.db.session import get_session_factory
from app.evaluation.dataset import Identity, QACase, Turn
from app.models.context import RequestContext, Role
from app.models.eval_case import DownvotedAnswer, EvalCaseRequest, EvalCaseView
from app.services import admin_service, audit_service
from app.services.document_store import find_document_key
from app.services.pii_service import redact_pii

SAVED = "saved"
DISMISSED = "dismissed"
NOT_IN_DOCUMENTS = "The documents do not contain this information."


class EvalCaseNotFoundError(Exception):
    """No such test case in this organization."""


def _view(row: EvalCase) -> EvalCaseView:
    return EvalCaseView(
        run_id=row.run_id,
        question=row.question,
        answerable=row.answerable,
        expected_answer=row.expected_answer,
        is_follow_up=bool(row.history),
        created_at=row.created_at,
    )


def list_unreviewed(tenant_id: str, days: int) -> list[DownvotedAnswer]:
    with get_session_factory()() as db:
        reviewed = set(db.scalars(select(EvalCase.run_id).where(EvalCase.tenant_id == tenant_id)))
    return admin_service.get_downvoted_answers(tenant_id, days, exclude=reviewed)


def _saved_rows(tenant_id: str) -> list[EvalCase]:
    query = (
        select(EvalCase)
        .where(EvalCase.tenant_id == tenant_id, EvalCase.status == SAVED)
        .order_by(EvalCase.created_at.desc())
    )
    with get_session_factory()() as db:
        return list(db.scalars(query))


def list_cases(tenant_id: str) -> list[EvalCaseView]:
    return [_view(row) for row in _saved_rows(tenant_id)]


def _question_from_trace(tenant_id: str, run_id: str) -> dict:
    """What to store so the question can be asked again. Raises AdminError if it isn't this org's."""
    inputs, metadata = admin_service.get_tenant_run(tenant_id, run_id)
    if not inputs.get("query") or not metadata.get("user_id"):
        raise admin_service.AdminError("Run not found.")
    return {
        "question": redact_pii(inputs["query"]).text,
        "history": [
            {"role": turn["role"], "content": redact_pii(turn["content"]).text}
            for turn in inputs.get("chat_history") or []
        ],
        "history_summary": redact_pii(inputs.get("history_summary") or "").text,
        "document_key": inputs.get("document_key"),
        "asked_by": metadata["user_id"],
        "asked_as_admin": metadata.get("role") == Role.ADMIN.value,
    }


def _put(tenant_id: str, run_id: str, values: dict) -> EvalCaseView:
    def write() -> EvalCaseView:
        with get_session_factory().begin() as db:
            row = db.get(EvalCase, (tenant_id, run_id))
            if row is None:
                row = EvalCase(tenant_id=tenant_id, run_id=run_id)
                db.add(row)
            for name, value in values.items():
                setattr(row, name, value)
            db.flush()
            return _view(row)

    try:
        return write()
    except IntegrityError:
        return write()  # another admin inserted it first, so this one updates it


def save_case(context: RequestContext, run_id: str, request: EvalCaseRequest) -> EvalCaseView:
    """Creates the test case, or changes its answer."""
    tenant_id = context.tenant_id
    with get_session_factory()() as db:
        existing = db.get(EvalCase, (tenant_id, run_id))
    values = {
        "status": SAVED,
        "answerable": request.answerable,
        "expected_answer": redact_pii(request.expected_answer).text,
    }
    # A saved case may outlive its trace, so changing one must not need it.
    if existing is None or existing.status != SAVED:
        values |= _question_from_trace(tenant_id, run_id)
    case = _put(tenant_id, run_id, values)
    _audit(context, audit_service.ACTION_EVAL_CASE_SAVED, run_id)
    return case


def dismiss(context: RequestContext, run_id: str) -> None:
    """Takes a downvoted answer off the list. Doesn't touch one that is already a test case."""
    admin_service.get_tenant_run(context.tenant_id, run_id)  # raises if it isn't this org's
    try:
        with get_session_factory().begin() as db:
            if db.get(EvalCase, (context.tenant_id, run_id)) is None:
                db.add(EvalCase(tenant_id=context.tenant_id, run_id=run_id, status=DISMISSED))
    except IntegrityError:
        pass  # another admin has just reviewed it


def remove(context: RequestContext, run_id: str) -> None:
    """Deletes a test case or undoes a dismissal. The answer returns to the list while its trace exists."""
    with get_session_factory().begin() as db:
        status = db.scalar(
            delete(EvalCase)
            .where(EvalCase.tenant_id == context.tenant_id, EvalCase.run_id == run_id)
            .returning(EvalCase.status)
        )
    if status is None:
        raise EvalCaseNotFoundError
    if status == SAVED:
        _audit(context, audit_service.ACTION_EVAL_CASE_DELETED, run_id)


def _audit(context: RequestContext, action: str, run_id: str) -> None:
    audit_service.log_event(
        context.tenant_id,
        context.user_id,
        str(context.email),
        action,
        details=f"Answer {run_id}",
        correlation_id=context.correlation_id,
    )


def _newest_key(tenant_id: str, document_key: str | None) -> str | None:
    """The document may have been replaced since the question was asked, which changes its key."""
    if document_key is None:
        return None
    return find_document_key(tenant_id, document_key.split("/")[1]) or document_key


def load_feedback_cases(tenant_id: str) -> list[QACase]:
    """The saved cases for scripts/run_eval.py. Each runs as the person who asked, so with their access."""
    return [
        QACase(
            id=row.run_id,
            category="feedback" if row.answerable else "unanswerable",
            question=row.question,
            ground_truth_answer=row.expected_answer or NOT_IN_DOCUMENTS,
            history=[Turn(**turn) for turn in row.history],
            history_summary=row.history_summary,
            document_key=_newest_key(tenant_id, row.document_key),
            identity=Identity(tenant_id=tenant_id, user_id=row.asked_by, is_admin=row.asked_as_admin),
        )
        for row in _saved_rows(tenant_id)
    ]
