import base64
from unittest.mock import MagicMock

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app.api import admin as admin_api
from app.core.dependencies import require_admin_context
from app.core.request_context import build_internal_request_context
from app.main import app
from app.services import auth_service, invite_service
from app.services.auth_service import AuthError
from scripts import create_invites_table

PASSWORD = "Passw0rd!"


@pytest.fixture
def client(monkeypatch):
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        monkeypatch.setattr(invite_service, "get_dynamodb_resource", lambda: dynamodb)
        monkeypatch.setattr(create_invites_table, "get_dynamodb_resource", lambda: dynamodb)
        monkeypatch.setattr(invite_service.settings, "invites_table", "invites")
        monkeypatch.setattr(invite_service.settings, "invite_signing_key", "k")
        create_invites_table.create_table("invites")
        create_invites_table.create_table("invites")  # safe to run again

        monkeypatch.setattr(admin_api.email_service, "send_invite_email", MagicMock())
        monkeypatch.setattr(admin_api.audit_service, "log_event", MagicMock())
        monkeypatch.setattr(auth_service, "join_org", MagicMock())
        _login_as_admin_of("org-a")
        yield TestClient(app)
        app.dependency_overrides.clear()


def _login_as_admin_of(org):
    app.dependency_overrides[require_admin_context] = lambda: build_internal_request_context(
        user_id="admin-1", email="admin@example.com", tenant_id=org, is_admin=True
    )


def _invite(client, email="vipin@example.com"):
    response = client.post("/admin/invites", json={"email": email})
    assert response.status_code == 200
    return response.json()["invite_url"].split("token=")[1]


def _join(client, token, email="vipin@example.com"):
    return client.post("/auth/join", json={"token": token, "email": email, "password": PASSWORD})


def _preview(client, token):
    return client.get("/auth/invite-preview", params={"token": token})


def test_invited_person_can_join_once(client):
    token = _invite(client, "Vipin@Example.com")

    assert _preview(client, token).json() == {"org_slug": "org-a", "email": "vipin@example.com"}
    assert _join(client, token, "VIPIN@example.com").status_code == 201
    auth_service.join_org.assert_called_once_with("vipin@example.com", PASSWORD, "org-a")

    second = _join(client, token)
    assert (second.status_code, second.json()["detail"]) == (400, "This invite link has already been used.")
    assert client.get("/admin/invites").json() == []


def test_forwarded_link_does_not_work_for_another_email(client):
    token = _invite(client)
    assert _join(client, token, "stranger@example.com").status_code == 400
    auth_service.join_org.assert_not_called()
    assert _join(client, token).status_code == 201  # the attempt did not use it up


def test_cancelled_link_stops_working(client):
    token = _invite(client)
    (row,) = client.get("/admin/invites").json()
    assert row["email"] == "vipin@example.com"

    assert client.delete(f"/admin/invites/{row['invite_id']}").status_code == 200
    assert admin_api.audit_service.log_event.call_args.args[-2:] == ("invite_cancelled", "vipin@example.com")
    assert _join(client, token).status_code == 400
    assert client.get("/admin/invites").json() == []
    assert client.delete(f"/admin/invites/{row['invite_id']}").status_code == 404


def test_other_org_cannot_see_or_cancel_an_invite(client):
    token = _invite(client)
    invite_id = client.get("/admin/invites").json()[0]["invite_id"]

    _login_as_admin_of("org-b")
    assert client.get("/admin/invites").json() == []
    assert client.delete(f"/admin/invites/{invite_id}").status_code == 404
    assert _preview(client, token).status_code == 200


def test_new_invite_replaces_the_open_one_for_that_email(client):
    old, other, new = _invite(client), _invite(client, "b@example.com"), _invite(client)
    assert [_preview(client, token).status_code for token in (old, other, new)] == [400, 200, 200]


def test_failed_signup_does_not_use_up_the_invite(client):
    token = _invite(client)
    auth_service.join_org.side_effect = AuthError("Password does not meet requirements")
    assert _join(client, token).status_code == 400
    auth_service.join_org.side_effect = None
    assert _join(client, token).status_code == 201


def test_two_requests_at_once_cannot_both_use_an_invite(client):
    invite = invite_service.get_usable_invite(_invite(client))
    invite_service.claim(invite)
    with pytest.raises(invite_service.InviteError):
        invite_service.claim(invite)


def test_expired_forged_and_old_links_are_rejected(client, monkeypatch):
    token = _invite(client)
    raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()

    def encode(text):
        return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")

    for bad in (encode(raw.replace("org-a", "org-b")), encode(raw[:-1] + "é"), encode("v1:org-a:99999999999:sig"), "x", ""):
        assert _preview(client, bad).status_code == 400

    later = invite_service.time.time() + invite_service.INVITE_TTL_SECONDS + 1
    monkeypatch.setattr(invite_service.time, "time", lambda: later)
    assert "expired" in _preview(client, token).json()["detail"]
