"""Groups of members, such as "HR", that a document can be shared with.

A document's shared_with list holds group IDs next to user IDs. Who is in a
group is read from the database on every access check, so adding or removing
someone takes effect at once, without re-indexing any document.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core.config import settings
from app.db.models.group import UserGroup, UserGroupMember
from app.db.session import get_session_factory
from app.models.context import RequestContext
from app.models.group import GroupRequest, GroupView
from app.services import audit_service, auth_service
from app.services.demo_service import VISITORS_ACCESS_ID

logger = logging.getLogger(__name__)

# User IDs are UUIDs, so a prefixed ID can't be mistaken for one.
GROUP_ID_PREFIX = "group:"
# Bedrock allows 10 conditions in one "or". A member's search needs one for each
# group, and two for documents they uploaded or were given directly.
MAX_GROUPS_PER_MEMBER = 8


class GroupNotFoundError(Exception):
    """This organization has no such group."""


class GroupError(Exception):
    """The change isn't allowed. The message is for the admin."""


def access_ids(context: RequestContext) -> frozenset[str]:
    """What a shared_with list must contain one of for this member to have access."""
    own = frozenset({context.user_id})
    if context.is_demo:
        return own | {VISITORS_ACCESS_ID}
    if not settings.groups_enabled:
        return own
    query = (
        select(UserGroup.group_id)
        .join(UserGroupMember, UserGroupMember.group_id == UserGroup.group_id)
        .where(UserGroup.tenant_id == context.tenant_id, UserGroupMember.user_id == context.user_id)
        .order_by(UserGroup.group_id)
        .limit(MAX_GROUPS_PER_MEMBER)
    )
    try:
        with get_session_factory()() as db:
            return own | frozenset(db.scalars(query))
    except SQLAlchemyError:
        # Less access, never more, and chat keeps working for the member's other documents.
        logger.exception("Groups are unavailable (tenant=%s correlation=%s)", context.tenant_id, context.correlation_id)
        return own


def list_groups(tenant_id: str) -> list[GroupView]:
    if not settings.groups_enabled:
        return []
    with get_session_factory()() as db:
        groups = list(
            db.scalars(select(UserGroup).where(UserGroup.tenant_id == tenant_id).order_by(func.lower(UserGroup.name)))
        )
        members = defaultdict(list)
        for row in db.scalars(
            select(UserGroupMember)
            .where(UserGroupMember.group_id.in_([group.group_id for group in groups]))
            .order_by(UserGroupMember.user_id)
        ):
            members[row.group_id].append(row.user_id)
    return [GroupView(group_id=g.group_id, name=g.name, member_ids=members[g.group_id]) for g in groups]


def save_group(context: RequestContext, request: GroupRequest, group_id: str | None = None) -> GroupView:
    """Creates a group, or gives an existing one this name and exactly these members."""
    tenant_id = context.tenant_id
    member_ids = sorted(set(request.member_ids))
    emails = {member.user_id: member.email for member in auth_service.list_org_members(tenant_id)}
    is_new = group_id is None
    group_id = group_id or f"{GROUP_ID_PREFIX}{uuid.uuid4().hex}"
    try:
        with get_session_factory().begin() as db:
            if is_new:
                db.add(UserGroup(group_id=group_id, tenant_id=tenant_id, name=request.name))
                current: set[str] = set()
            else:
                # Locked, so two admins saving at once don't mix their member lists.
                group = db.scalar(
                    select(UserGroup)
                    .where(UserGroup.group_id == group_id, UserGroup.tenant_id == tenant_id)
                    .with_for_update()
                )
                if group is None:
                    raise GroupNotFoundError
                group.name = request.name
                current = set(
                    db.scalars(select(UserGroupMember.user_id).where(UserGroupMember.group_id == group_id))
                )
            db.flush()
            added = set(member_ids) - current
            if not added <= emails.keys():
                raise GroupError("Someone you added isn't in this organization any more. Reload the page.")
            full = db.scalars(
                select(UserGroupMember.user_id)
                .where(UserGroupMember.user_id.in_(added))
                .group_by(UserGroupMember.user_id)
                .having(func.count() >= MAX_GROUPS_PER_MEMBER)
            ).all()
            if full:
                names = ", ".join(sorted(emails[user_id] for user_id in full))
                raise GroupError(f"A member can be in at most {MAX_GROUPS_PER_MEMBER} groups. Already in that many: {names}")
            db.execute(
                delete(UserGroupMember).where(
                    UserGroupMember.group_id == group_id, UserGroupMember.user_id.in_(current - set(member_ids))
                )
            )
            db.add_all(UserGroupMember(group_id=group_id, user_id=user_id) for user_id in sorted(added))
    except IntegrityError as exc:
        raise GroupError("There is already a group with this name.") from exc
    action = audit_service.ACTION_GROUP_CREATED if is_new else audit_service.ACTION_GROUP_UPDATED
    _audit(context, action, request.name, f"{len(member_ids)} member(s)")
    return GroupView(group_id=group_id, name=request.name, member_ids=member_ids)


def delete_group(context: RequestContext, group_id: str) -> None:
    """Documents keep the ID in their lists, where it no longer gives anyone access. IDs aren't reused."""
    with get_session_factory().begin() as db:
        group = db.scalar(
            select(UserGroup).where(UserGroup.group_id == group_id, UserGroup.tenant_id == context.tenant_id)
        )
        if group is None:
            raise GroupNotFoundError
        name = group.name
        db.execute(delete(UserGroupMember).where(UserGroupMember.group_id == group_id))
        db.delete(group)
    _audit(context, audit_service.ACTION_GROUP_DELETED, name)


def _audit(context: RequestContext, action: str, name: str, details: str | None = None) -> None:
    audit_service.log_event(
        context.tenant_id,
        context.user_id,
        str(context.email),
        action,
        target=name,
        details=details,
        correlation_id=context.correlation_id,
    )
