"""Creates or updates the Bedrock Guardrail that screens questions and answers.

    python -m scripts.create_guardrail             # shows what would change
    python -m scripts.create_guardrail --apply     # creates or updates the draft
    python -m scripts.create_guardrail --publish   # also publishes a numbered version

Test the draft first (scripts/check_guardrail.py). Production uses a numbered
version, so a later edit of the draft can't change it unannounced.

Needs bedrock:ListGuardrails, CreateGuardrail, UpdateGuardrail and
CreateGuardrailVersion.
"""

from __future__ import annotations

import argparse
import json
import time

from app.core.aws_clients import get_boto3_session

NAME = "enterprise-rag-guardrail"
BLOCKED_MESSAGE = "I can't help with that request. If it was a normal work question, please try different words."
# The Classic tier understands only English, French and Spanish. Standard adds
# Hindi and others, and needs this profile: AWS may screen the text in another US region.
CROSS_REGION_PROFILE = "us.guardrail.v1:0"

_BOTH = ("HATE", "INSULTS", "SEXUAL", "VIOLENCE", "MISCONDUCT")
# MEDIUM didn't remove the false alarms listed in the README for prompt attacks or violence.
CONTENT_FILTERS = [{"type": name, "inputStrength": "HIGH", "outputStrength": "HIGH"} for name in _BOTH] + [
    # Only for questions; the API requires NONE for answers.
    {"type": "PROMPT_ATTACK", "inputStrength": "HIGH", "outputStrength": "NONE"},
]

# AWS has no built-in type for these. Credentials and card numbers are masked by
# app/services/pii_service.py instead, which keeps the rest of the answer. Email
# addresses and phone numbers are often the answer ("who do I report it to?").
REGEXES = [
    {
        "name": "aadhaar",
        "description": "Indian Aadhaar number, written in groups of four",
        "pattern": r"\b[2-9][0-9]{3}[ -][0-9]{4}[ -][0-9]{4}\b",
        "action": "BLOCK",
    },
    {
        "name": "pan",
        "description": "Indian income tax PAN",
        "pattern": r"\b[A-Z]{3}[ABCFGHLJPT][A-Z][0-9]{4}[A-Z]\b",
        "action": "BLOCK",
    },
]


def definition() -> dict:
    return {
        "name": NAME,
        "description": "Screens RAG user queries and generated answers.",
        "contentPolicyConfig": {"filtersConfig": CONTENT_FILTERS, "tierConfig": {"tierName": "STANDARD"}},
        "sensitiveInformationPolicyConfig": {"regexesConfig": REGEXES},
        "crossRegionConfig": {"guardrailProfileIdentifier": CROSS_REGION_PROFILE},
        "blockedInputMessaging": BLOCKED_MESSAGE,
        "blockedOutputsMessaging": BLOCKED_MESSAGE,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="Create or update the draft")
    parser.add_argument("--publish", action="store_true", help="Also publish the draft as a numbered version")
    args = parser.parse_args()

    client = get_boto3_session().client("bedrock")
    pages = client.get_paginator("list_guardrails").paginate()
    guardrail_id = next((g["id"] for page in pages for g in page["guardrails"] if g["name"] == NAME), None)
    if not (args.apply or args.publish):
        print(f"Would {'update ' + guardrail_id if guardrail_id else 'create a guardrail'}:")
        print(json.dumps(definition(), indent=2))
        return

    if guardrail_id:
        client.update_guardrail(guardrailIdentifier=guardrail_id, **definition())
    else:
        guardrail_id = client.create_guardrail(**definition())["guardrailId"]
    # A change takes a few seconds, and only a READY draft can be published.
    while (status := client.get_guardrail(guardrailIdentifier=guardrail_id)["status"]) in ("CREATING", "UPDATING"):
        time.sleep(1)
    if status != "READY":
        raise SystemExit(f"The guardrail is {status}.")
    version = "DRAFT"
    if args.publish:
        version = client.create_guardrail_version(guardrailIdentifier=guardrail_id)["version"]
    print(f"BEDROCK_GUARDRAIL_ID={guardrail_id}")
    print(f"BEDROCK_GUARDRAIL_VERSION={version}")


if __name__ == "__main__":
    main()
