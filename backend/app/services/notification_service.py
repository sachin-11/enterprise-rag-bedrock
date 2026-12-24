"""Emails every enabled admin of an organization."""

from __future__ import annotations

import logging

from fastapi.concurrency import run_in_threadpool

from app.services import auth_service, email_service

logger = logging.getLogger(__name__)


async def notify_org_admins(tenant_id: str, subject: str, message: str) -> list[str]:
    """Returns the addresses that were actually sent to."""
    members = await run_in_threadpool(auth_service.list_org_members, tenant_id)
    notified: list[str] = []
    for email in [m.email for m in members if m.is_admin and m.enabled]:
        try:
            await run_in_threadpool(email_service.send_admin_notification_email, email, subject, message)
            notified.append(email)
        except email_service.EmailSendError as exc:
            logger.warning("Notification email to %s failed: %s", email, exc)
    return notified
