from scripts.create_app_iam_user import build_policy


def _statements(deny_prefixes=()):
    return {s["Sid"]: s for s in build_policy("123456789012", list(deny_prefixes))["Statement"]}


def test_policy_names_every_action_and_never_grants_all_resources():
    for statement in _statements().values():
        assert statement["Effect"] == "Allow"
        assert not [action for action in statement["Action"] if "*" in action]
        assert statement["Resource"] != "*"


def test_app_cannot_change_or_delete_audit_events():
    assert _statements()["AuditLog"]["Action"] == ["dynamodb:PutItem", "dynamodb:Query"]


def test_denied_folder_is_blocked_for_files_and_listing():
    statements = _statements(["interviews"])
    files, listing = statements["OtherProjectsFiles"], statements["ListOtherProjectsFiles"]
    assert (files["Effect"], listing["Effect"]) == ("Deny", "Deny")
    assert files["Resource"][0].endswith("/interviews/*")
    assert listing["Condition"] == {"StringLike": {"s3:prefix": ["interviews/*"]}}


def test_guardrail_permission_is_added_with_its_id(monkeypatch):
    monkeypatch.setattr("scripts.create_app_iam_user.settings.bedrock_guardrail_id", "")
    assert "Guardrail" not in _statements()
    monkeypatch.setattr("scripts.create_app_iam_user.settings.bedrock_guardrail_id", "gr1")
    assert _statements()["Guardrail"]["Resource"][0].endswith(":guardrail/gr1")
    test_policy_names_every_action_and_never_grants_all_resources()


def test_earlier_versions_get_their_own_bucket_permissions(monkeypatch):
    monkeypatch.setattr("scripts.create_app_iam_user.settings.s3_versions_bucket_name", "")
    assert "DocumentVersions" not in _statements()
    monkeypatch.setattr("scripts.create_app_iam_user.settings.s3_versions_bucket_name", "old-files")
    assert _statements()["DocumentVersions"]["Resource"] == "arn:aws:s3:::old-files/*/*/*"
    test_policy_names_every_action_and_never_grants_all_resources()
