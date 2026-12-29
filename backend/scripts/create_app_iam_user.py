"""Create or update the IAM user the deployed backend runs as.

    python -m scripts.create_app_iam_user enterprise-rag-app --deny-prefix interviews

Reads resource names from .env and grants only the calls the app makes on them.
--deny-prefix blocks a top-level folder in the documents bucket that belongs to
something else: an organization's name is its folder name, so signing up with
that name would otherwise open the folder. Repeat it for each folder.

The guardrail is included when BEDROCK_GUARDRAIL_ID is set. Not included, because
the default setup does not use them: Bedrock models and reranking, and OpenSearch. Add them here before turning one on.

Run it with admin credentials. It does not create an access key.
"""

from __future__ import annotations

import argparse
import json

from app.core.aws_clients import get_boto3_session
from app.core.config import settings

POLICY_NAME = "enterprise-rag-app"


def build_policy(account_id: str, deny_prefixes: list[str]) -> dict:
    region = settings.aws_region
    bucket = f"arn:aws:s3:::{settings.s3_bucket_name}"
    tables = f"arn:aws:dynamodb:{region}:{account_id}:table"

    def allow(sid: str, actions: list[str], resource: str | list[str], condition: dict | None = None) -> dict:
        statement = {"Sid": sid, "Effect": "Allow", "Action": actions, "Resource": resource}
        return {**statement, "Condition": condition} if condition else statement

    statements = [
        # Documents are stored as {org}/{document_id}/{filename}.
        allow("DocumentFiles", ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], f"{bucket}/*/*/*"),
        allow("ListOneOrgsDocuments", ["s3:ListBucket"], bucket, {"StringLike": {"s3:prefix": "?*/*"}}),
        allow(
            "KnowledgeBase",
            [
                "bedrock:Retrieve",
                "bedrock:ListDataSources",
                "bedrock:ListKnowledgeBaseDocuments",
                "bedrock:StartIngestionJob",
                "bedrock:GetIngestionJob",
                "bedrock:ListIngestionJobs",
            ],
            f"arn:aws:bedrock:{region}:{account_id}:knowledge-base/{settings.bedrock_kb_id}",
        ),
        allow(
            "Conversations",
            [
                "dynamodb:GetItem",
                "dynamodb:PutItem",
                "dynamodb:UpdateItem",
                "dynamodb:DeleteItem",
                "dynamodb:Query",
                "dynamodb:BatchWriteItem",
            ],
            [f"{tables}/{settings.dynamodb_conversations_table}", f"{tables}/{settings.dynamodb_messages_table}"],
        ),
        # No update or delete: the app can add audit events but not change them.
        allow("AuditLog", ["dynamodb:PutItem", "dynamodb:Query"], f"{tables}/{settings.audit_log_table}"),
        allow(
            "Invites",
            ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query"],
            f"{tables}/{settings.invites_table}",
        ),
        # Sign-up, confirm and password reset are public Cognito calls that need no IAM permission.
        allow(
            "Users",
            [
                "cognito-idp:AdminInitiateAuth",
                "cognito-idp:AdminUserGlobalSignOut",
                "cognito-idp:AdminAddUserToGroup",
                "cognito-idp:AdminRemoveUserFromGroup",
                "cognito-idp:AdminDisableUser",
                "cognito-idp:AdminEnableUser",
                "cognito-idp:CreateGroup",
                "cognito-idp:ListUsersInGroup",
            ],
            f"arn:aws:cognito-idp:{settings.cognito_region}:{account_id}:userpool/{settings.cognito_user_pool_id}",
        ),
        # Any identity, because the SES sandbox also checks the recipient's. The sender is fixed.
        allow(
            "Email",
            ["ses:SendEmail"],
            f"arn:aws:ses:{region}:{account_id}:identity/*",
            {"StringEquals": {"ses:FromAddress": settings.ses_sender_email}},
        ),
    ]
    if settings.s3_versions_bucket_name:
        versions = f"arn:aws:s3:::{settings.s3_versions_bucket_name}"
        statements += [
            allow("DocumentVersions", ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], f"{versions}/*/*/*"),
            allow("ListOneDocumentsVersions", ["s3:ListBucket"], versions, {"StringLike": {"s3:prefix": "?*/?*/*"}}),
        ]
    if settings.bedrock_guardrail_id:
        # The profile may screen the text in any of these regions.
        profiles = [
            f"arn:aws:bedrock:{name}:{account_id}:guardrail-profile/us.guardrail.v1:0"
            for name in ("us-east-1", "us-east-2", "us-west-2")
        ]
        guardrail = f"arn:aws:bedrock:{region}:{account_id}:guardrail/{settings.bedrock_guardrail_id}"
        statements.append(allow("Guardrail", ["bedrock:ApplyGuardrail"], [guardrail, *profiles]))
    if deny_prefixes:
        statements += [
            {
                "Sid": "OtherProjectsFiles",
                "Effect": "Deny",
                "Action": "s3:*",
                "Resource": [f"{bucket}/{prefix}/*" for prefix in deny_prefixes],
            },
            {
                "Sid": "ListOtherProjectsFiles",
                "Effect": "Deny",
                "Action": "s3:ListBucket",
                "Resource": bucket,
                "Condition": {"StringLike": {"s3:prefix": [f"{prefix}/*" for prefix in deny_prefixes]}},
            },
        ]
    return {"Version": "2012-10-17", "Statement": statements}


def _save_policy(iam, arn: str, policy: str) -> None:
    """A managed policy, because an inline user policy is limited to 2,048 characters."""
    try:
        iam.create_policy(PolicyName=POLICY_NAME, PolicyDocument=policy)
        return
    except iam.exceptions.EntityAlreadyExistsException:
        pass
    # IAM keeps at most 5 versions, so drop the previous ones first.
    for version in iam.list_policy_versions(PolicyArn=arn)["Versions"]:
        if not version["IsDefaultVersion"]:
            iam.delete_policy_version(PolicyArn=arn, VersionId=version["VersionId"])
    iam.create_policy_version(PolicyArn=arn, PolicyDocument=policy, SetAsDefault=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("user_name")
    parser.add_argument("--deny-prefix", action="append", default=[], metavar="FOLDER")
    args = parser.parse_args()

    needed = (
        "aws_region", "s3_bucket_name", "bedrock_kb_id", "dynamodb_conversations_table", "dynamodb_messages_table",
        "audit_log_table", "invites_table", "cognito_region", "cognito_user_pool_id", "ses_sender_email",
    )  # fmt: skip
    missing = [name for name in needed if not getattr(settings, name)]
    if missing:
        parser.error(f"not set in .env: {', '.join(missing)}")

    session = get_boto3_session()
    account_id = session.client("sts").get_caller_identity()["Account"]
    policy = json.dumps(build_policy(account_id, args.deny_prefix), indent=2)
    iam = session.client("iam")
    try:
        iam.create_user(UserName=args.user_name)
    except iam.exceptions.EntityAlreadyExistsException:
        print(f"{args.user_name} already exists, updating its policy")
    _save_policy(iam, f"arn:aws:iam::{account_id}:policy/{POLICY_NAME}", policy)
    iam.attach_user_policy(UserName=args.user_name, PolicyArn=f"arn:aws:iam::{account_id}:policy/{POLICY_NAME}")
    print(policy)


if __name__ == "__main__":
    main()
