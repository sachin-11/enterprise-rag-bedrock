"""What the admin page gets when LangSmith or AWS is down."""

import pytest
from botocore.exceptions import ClientError
from langsmith.utils import LangSmithConnectionError

import test_chat_endpoint as chat
from app.services.auth_service import OrgMember

ORIGIN = {"Origin": "http://localhost:3000"}


@pytest.fixture(autouse=True)
def _admin():
    chat._as_user("tenant-a", is_admin=True)


def _fails(error):
    def fail(*args, **kwargs):
        raise error

    return fail


@pytest.mark.parametrize(
    "path, target",
    [
        ("/admin/stats", "app.services.admin_service.get_org_stats"),
        ("/admin/live-quality", "app.services.admin_service.get_live_quality"),
        ("/admin/audit-log", "app.services.audit_service.list_events"),
    ],
)
@pytest.mark.parametrize(
    "error",
    [
        LangSmithConnectionError("https://api.smith.langchain.com key=secret"),
        ClientError({"Error": {"Code": "AccessDenied", "Message": "arn:secret"}}, "Query"),
    ],
)
def test_the_browser_can_read_the_error(monkeypatch, path, target, error):
    monkeypatch.setattr(target, _fails(error))
    response = chat.client.get(path, headers=ORIGIN)
    assert response.status_code == 502
    assert "Please try again" in response.json()["detail"]
    assert "secret" not in response.text
    # Without this header the browser hides the response from the page.
    assert response.headers["access-control-allow-origin"] == ORIGIN["Origin"]


def test_members_are_listed_without_usage_data(monkeypatch):
    member = OrgMember(user_id="u1", email="a@example.com", enabled=True, status="CONFIRMED", is_admin=False)
    monkeypatch.setattr("app.services.auth_service.list_org_members", lambda tenant_id: [member])
    monkeypatch.setattr("app.services.admin_service.get_user_breakdown", _fails(LangSmithConnectionError("down")))
    row = chat.client.get("/admin/users").json()["members"][0]
    assert (row["email"], row["query_count"], row["total_cost"]) == ("a@example.com", None, None)

    monkeypatch.setattr("app.services.admin_service.get_user_breakdown", lambda *args: {})
    assert chat.client.get("/admin/users").json()["members"][0]["query_count"] == 0
