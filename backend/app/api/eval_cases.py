from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.dependencies import require_admin_context
from app.models.context import RequestContext
from app.models.eval_case import DownvotedAnswersResponse, EvalCaseRequest, EvalCasesResponse, EvalCaseView
from app.services import eval_case_service
from app.services.admin_service import AdminError
from app.services.eval_case_service import EvalCaseNotFoundError

router = APIRouter(prefix="/admin", tags=["admin"])


def _require_enabled() -> None:
    if not settings.feedback_cases_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Test cases from feedback aren't turned on.")


async def _run(action, *args):
    try:
        return await run_in_threadpool(action, *args)
    except (AdminError, EvalCaseNotFoundError) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This answer doesn't exist any more.") from exc


@router.get("/downvoted-answers", response_model=DownvotedAnswersResponse)
async def list_downvoted_answers(
    days: int = 30, context: RequestContext = Depends(require_admin_context)
) -> DownvotedAnswersResponse:
    if not settings.feedback_cases_enabled:
        return DownvotedAnswersResponse(enabled=False, answers=[])
    answers = await run_in_threadpool(eval_case_service.list_unreviewed, context.tenant_id, days)
    return DownvotedAnswersResponse(enabled=True, answers=answers)


@router.post(
    "/downvoted-answers/{run_id}/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    dependencies=[Depends(_require_enabled)],
)
async def dismiss(run_id: UUID, context: RequestContext = Depends(require_admin_context)) -> None:
    await _run(eval_case_service.dismiss, context, str(run_id))


@router.get("/eval-cases", response_model=EvalCasesResponse)
async def list_eval_cases(context: RequestContext = Depends(require_admin_context)) -> EvalCasesResponse:
    if not settings.feedback_cases_enabled:
        return EvalCasesResponse(cases=[])
    return EvalCasesResponse(cases=await run_in_threadpool(eval_case_service.list_cases, context.tenant_id))


@router.put("/eval-cases/{run_id}", response_model=EvalCaseView, dependencies=[Depends(_require_enabled)])
async def save_eval_case(
    run_id: UUID, payload: EvalCaseRequest, context: RequestContext = Depends(require_admin_context)
) -> EvalCaseView:
    return await _run(eval_case_service.save_case, context, str(run_id), payload)


@router.delete(
    "/eval-cases/{run_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    dependencies=[Depends(_require_enabled)],
)
async def delete_eval_case(run_id: UUID, context: RequestContext = Depends(require_admin_context)) -> None:
    await _run(eval_case_service.remove, context, str(run_id))
