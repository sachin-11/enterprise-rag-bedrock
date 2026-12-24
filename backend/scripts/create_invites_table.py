"""Create the DynamoDB table for org invites. Safe to run again.

    python -m scripts.create_invites_table enterprise-rag-invites

Then set DYNAMODB_INVITES_TABLE to that name. The app itself needs only
GetItem, PutItem, UpdateItem and Query on the table.
"""

from __future__ import annotations

import sys

from app.core.aws_clients import get_dynamodb_resource


def create_table(name: str) -> None:
    client = get_dynamodb_resource().meta.client
    try:
        client.create_table(
            TableName=name,
            KeySchema=[
                {"AttributeName": "tenant_id", "KeyType": "HASH"},
                {"AttributeName": "invite_id", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "tenant_id", "AttributeType": "S"},
                {"AttributeName": "invite_id", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
    except client.exceptions.ResourceInUseException:
        print(f"{name} already exists")
    client.get_waiter("table_exists").wait(TableName=name)

    ttl = client.describe_time_to_live(TableName=name)["TimeToLiveDescription"]["TimeToLiveStatus"]
    if ttl == "DISABLED":
        client.update_time_to_live(
            TableName=name, TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires_at"}
        )
    print(f"{name} is ready")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    create_table(sys.argv[1])
