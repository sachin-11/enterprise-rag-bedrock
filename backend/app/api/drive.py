from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool

from app.core.dependencies import require_admin_context
from app.models.context import RequestContext
from app.models.drive import ConnectFolderRequest, DriveFoldersResponse
from app.services import drive_sync_service, google_drive
from app.services.drive_sync_service import DriveConnectError, FolderNotFoundError
from app.services.google_drive import DriveError

router = APIRouter(prefix="/admin/drive-folders", tags=["admin"])


async def _run(action, *args):
    if not drive_sync_service.is_enabled():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Google Drive isn't turned on.")
    try:
        return await run_in_threadpool(action, *args)
    except FolderNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This folder isn't connected any more.") from exc
    except DriveConnectError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except DriveError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"{exc} Please try again.") from exc


@router.get("", response_model=DriveFoldersResponse)
async def list_folders(context: RequestContext = Depends(require_admin_context)) -> DriveFoldersResponse:
    if not drive_sync_service.is_enabled():
        return DriveFoldersResponse(enabled=False)
    return DriveFoldersResponse(
        enabled=True,
        account_email=google_drive.account_email(),
        code=drive_sync_service.tenant_code(context.tenant_id),
        folders=await _run(drive_sync_service.list_folders, context.tenant_id),
    )


@router.post("", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def connect_folder(
    payload: ConnectFolderRequest,
    background_tasks: BackgroundTasks,
    context: RequestContext = Depends(require_admin_context),
) -> None:
    folder = await _run(drive_sync_service.connect, context, payload.url, payload.group_ids)
    background_tasks.add_task(drive_sync_service.sync_now, folder)


@router.post("/{folder_id}/sync", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def sync_folder(
    folder_id: str, background_tasks: BackgroundTasks, context: RequestContext = Depends(require_admin_context)
) -> None:
    if folder := await _run(drive_sync_service.claim_folder, context.tenant_id, folder_id):
        background_tasks.add_task(drive_sync_service.sync_now, folder)


@router.delete("/{folder_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def disconnect_folder(folder_id: str, context: RequestContext = Depends(require_admin_context)) -> None:
    await _run(drive_sync_service.disconnect, context, folder_id)
