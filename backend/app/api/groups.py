from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.dependencies import require_admin_context
from app.models.context import RequestContext
from app.models.group import GroupListResponse, GroupRequest, GroupView
from app.services import group_service
from app.services.auth_service import AuthError
from app.services.group_service import GroupError, GroupNotFoundError

router = APIRouter(prefix="/admin/groups", tags=["admin"])


async def _run(action, *args):
    if not settings.groups_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Groups aren't turned on.")
    try:
        return await run_in_threadpool(action, *args)
    except GroupNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This group doesn't exist any more.") from exc
    except GroupError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc


@router.get("", response_model=GroupListResponse)
async def list_groups(context: RequestContext = Depends(require_admin_context)) -> GroupListResponse:
    groups = await run_in_threadpool(group_service.list_groups, context.tenant_id)
    return GroupListResponse(enabled=settings.groups_enabled, groups=groups)


@router.post("", response_model=GroupView, status_code=status.HTTP_201_CREATED)
async def create_group(
    payload: GroupRequest, context: RequestContext = Depends(require_admin_context)
) -> GroupView:
    return await _run(group_service.save_group, context, payload)


@router.put("/{group_id}", response_model=GroupView)
async def update_group(
    group_id: str, payload: GroupRequest, context: RequestContext = Depends(require_admin_context)
) -> GroupView:
    return await _run(group_service.save_group, context, payload, group_id)


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_group(group_id: str, context: RequestContext = Depends(require_admin_context)) -> None:
    await _run(group_service.delete_group, context, group_id)
