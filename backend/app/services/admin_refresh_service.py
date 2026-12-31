"""Prepares the admin page's data in the background, so that opening the page doesn't wait for LangSmith."""

from __future__ import annotations

import logging

from app.core.config import settings
from app.services import admin_cache, admin_service, eval_case_service, run_history_service
from app.services.feedback_service import FEEDBACK_KEY
from app.services.online_eval_service import GROUNDED_KEY

logger = logging.getLogger(__name__)

# Organizations prepared per sync, besides those with new feedback. Each takes 2 to 6 LangSmith requests.
OTHERS_PER_SYNC = 3
_last_prepared = ""


def refresh() -> None:
    """Does nothing unless a sync is due, so it can be called often."""
    changed = run_history_service.sync([FEEDBACK_KEY, GROUNDED_KEY])
    if changed is None:
        return
    for tenant_id in changed:
        admin_cache.invalidate(tenant_id)
    for tenant_id in [*sorted(changed), *_next_tenants(changed)]:
        try:
            _prepare(tenant_id)
        except Exception:
            logger.warning("Admin data wasn't prepared (tenant=%s)", tenant_id, exc_info=True)


def _next_tenants(exclude: set[str]) -> list[str]:
    """Takes turns, so every active organization is prepared now and then."""
    global _last_prepared
    tenants = [tenant_id for tenant_id in run_history_service.active_tenants() if tenant_id not in exclude]
    tenants.sort(key=lambda tenant_id: (tenant_id <= _last_prepared, tenant_id))
    chosen = tenants[:OTHERS_PER_SYNC]
    if chosen:
        _last_prepared = chosen[-1]
    return chosen


def _prepare(tenant_id: str) -> None:
    # Reading them is enough: admin_cache loads what is missing or out of date.
    # The numbers of days are the ones the page asks for.
    admin_service.get_live_quality(tenant_id, days=7)
    if settings.feedback_cases_enabled:
        eval_case_service.list_unreviewed(tenant_id, days=30)
