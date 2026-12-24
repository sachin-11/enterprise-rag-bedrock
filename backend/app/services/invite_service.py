"""Org invites: one email address, one use, cancellable.

The link carries an HMAC-signed reference to a stored invite. The stored row is
what makes an invite single-use and cancellable, and it holds the invited email,
so a forwarded link can't be used with another address. The signature means the
invite ids shown to admins can't be turned into links.

DynamoDB table: PK tenant_id, SK invite_id, TTL on expires_at (see
scripts/create_invites_table.py).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import uuid
from dataclasses import dataclass

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from app.core.aws_clients import get_dynamodb_resource
from app.core.config import settings

TOKEN_VERSION = "v2"
INVITE_TTL_SECONDS = 7 * 24 * 60 * 60

PENDING = "pending"
USED = "used"
CANCELLED = "cancelled"

_UNUSABLE = {
    USED: "This invite link has already been used.",
    CANCELLED: "This invite link has been cancelled. Ask your admin for a new one.",
}


class InviteError(Exception):
    """Raised for an invite that is invalid, expired, used or cancelled."""


@dataclass(frozen=True)
class Invite:
    org_slug: str
    invite_id: str
    email: str
    invited_by: str
    created_at: int
    expires_at: int


def _table():
    return get_dynamodb_resource().Table(settings.invites_table)


def _sign(payload: str) -> str:
    return hmac.new(settings.invite_signing_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _token(org_slug: str, invite_id: str) -> str:
    # org_slug can never contain ":" (ORG_SLUG_PATTERN in models/user.py).
    payload = f"{TOKEN_VERSION}:{org_slug}:{invite_id}"
    raw = f"{payload}:{_sign(payload)}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("utf-8").rstrip("=")


def _from_item(item: dict) -> Invite:
    return Invite(
        org_slug=item["tenant_id"],
        invite_id=item["invite_id"],
        email=item["email"],
        invited_by=item["invited_by"],
        created_at=int(item["created_at"]),
        expires_at=int(item["expires_at"]),
    )


def create_invite(org_slug: str, email: str, invited_by: str) -> str:
    """Returns the link token. Replaces any open invite for the same address."""
    email = email.lower()
    for invite in list_pending(org_slug):
        if invite.email == email:
            cancel(org_slug, invite.invite_id)

    now = int(time.time())
    invite_id = uuid.uuid4().hex
    _table().put_item(
        Item={
            "tenant_id": org_slug,
            "invite_id": invite_id,
            "email": email,
            "invited_by": invited_by,
            "status": PENDING,
            "created_at": now,
            "expires_at": now + INVITE_TTL_SECONDS,
        }
    )
    return _token(org_slug, invite_id)


def get_usable_invite(token: str) -> Invite:
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("utf-8")).decode("utf-8")
        version, org_slug, invite_id, signature = raw.split(":")
    except ValueError as exc:
        raise InviteError("This invite link is invalid.") from exc

    if version == "v1":
        # Links from before invites were tied to an email address.
        raise InviteError("This invite link no longer works. Ask your admin for a new one.")
    if not hmac.compare_digest(
        signature.encode("utf-8"), _sign(f"{TOKEN_VERSION}:{org_slug}:{invite_id}").encode("utf-8")
    ):
        raise InviteError("This invite link is invalid.")

    item = _table().get_item(Key={"tenant_id": org_slug, "invite_id": invite_id}, ConsistentRead=True).get("Item")
    # DynamoDB can take days to remove an expired row, so check the time too.
    if item is None or int(item["expires_at"]) <= time.time():
        raise InviteError("This invite link has expired. Ask your admin for a new one.")
    if item["status"] != PENDING:
        raise InviteError(_UNUSABLE[item["status"]])
    return _from_item(item)


def _change_status(org_slug: str, invite_id: str, old: str, new: str) -> Invite | None:
    """None if the invite was not in the old state. Atomic, so two requests can't both succeed."""
    try:
        response = _table().update_item(
            Key={"tenant_id": org_slug, "invite_id": invite_id},
            UpdateExpression="SET #status = :new",
            ConditionExpression=Attr("status").eq(old),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":new": new},
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return None
        raise
    return _from_item(response["Attributes"])


def claim(invite: Invite) -> None:
    """Marks the invite used. Call before creating the account."""
    if not _change_status(invite.org_slug, invite.invite_id, PENDING, USED):
        raise InviteError("This invite link has already been used or cancelled.")


def release(invite: Invite) -> None:
    """Undoes claim() when the account could not be created, e.g. for a weak password."""
    _change_status(invite.org_slug, invite.invite_id, USED, PENDING)


def cancel(org_slug: str, invite_id: str) -> Invite | None:
    """None if the invite is not open, or not this org's."""
    return _change_status(org_slug, invite_id, PENDING, CANCELLED)


def list_pending(org_slug: str) -> list[Invite]:
    """Newest first."""
    query = {
        "KeyConditionExpression": Key("tenant_id").eq(org_slug),
        "FilterExpression": Attr("status").eq(PENDING) & Attr("expires_at").gt(int(time.time())),
        "ConsistentRead": True,
    }
    items: list[dict] = []
    while True:
        page = _table().query(**query)
        items.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            break
        query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return sorted((_from_item(item) for item in items), key=lambda invite: invite.created_at, reverse=True)
