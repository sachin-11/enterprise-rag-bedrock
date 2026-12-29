from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.dependencies import get_request_context, require_admin_context
from app.models.context import RequestContext
from app.models.ticket import TicketListResponse, TicketView
from app.services import ticket_service
from app.services.ticket_service import TicketNotFoundError, TicketStateError

router = APIRouter(tags=["tickets"])


async def _run(action: Callable[[RequestContext, str], TicketView], context: RequestContext, ticket_id: str) -> TicketView:
    if not settings.tickets_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tickets aren't turned on.")
    try:
        return await run_in_threadpool(action, context, ticket_id)
    except TicketNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This ticket doesn't exist.") from exc
    except TicketStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.get("/tickets/{ticket_id}", response_model=TicketView)
async def get_ticket(ticket_id: str, context: RequestContext = Depends(get_request_context)) -> TicketView:
    return await _run(ticket_service.get_ticket, context, ticket_id)


@router.post("/tickets/{ticket_id}/confirm", response_model=TicketView)
async def confirm_ticket(ticket_id: str, context: RequestContext = Depends(get_request_context)) -> TicketView:
    return await _run(ticket_service.confirm_ticket, context, ticket_id)


@router.post("/tickets/{ticket_id}/cancel", response_model=TicketView)
async def cancel_ticket(ticket_id: str, context: RequestContext = Depends(get_request_context)) -> TicketView:
    return await _run(ticket_service.cancel_ticket, context, ticket_id)


@router.get("/admin/tickets", response_model=TicketListResponse)
async def list_org_tickets(context: RequestContext = Depends(require_admin_context)) -> TicketListResponse:
    if not settings.tickets_enabled:
        return TicketListResponse(enabled=False, tickets=[])
    tickets = await run_in_threadpool(ticket_service.list_org_tickets, context.tenant_id)
    return TicketListResponse(enabled=True, tickets=tickets)


@router.post("/admin/tickets/{ticket_id}/resolve", response_model=TicketView)
async def resolve_ticket(ticket_id: str, context: RequestContext = Depends(require_admin_context)) -> TicketView:
    return await _run(ticket_service.resolve_ticket, context, ticket_id)
