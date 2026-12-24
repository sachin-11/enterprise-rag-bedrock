"""Uploads eval/corpus to S3 and syncs the Knowledge Base.

Writes only under the two synthetic tenant prefixes in eval/corpus/manifest.json
("eval-tenant/", "eval-rival-tenant/"). Keys are fixed, so re-running
overwrites the same objects. Without --apply it only prints what it would do.

One document (vendor-notes.md) contains a prompt-injection payload on purpose.
Prefer a non-production Knowledge Base.

Usage:
    poetry run python scripts/seed_eval_corpus.py
    poetry run python scripts/seed_eval_corpus.py --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.aws_clients import get_s3_client  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.evaluation.dataset import CORPUS_DIR, CorpusDocument, load_corpus_manifest  # noqa: E402
from app.services.bedrock_kb_service import (  # noqa: E402
    SHARED_WITH_METADATA_KEY,
    TENANT_ID_METADATA_KEY,
    UPLOADED_BY_METADATA_KEY,
    sync_knowledge_base,
)


def object_key(doc: CorpusDocument) -> str:
    # Same "{tenant_id}/{document_id}/{filename}" layout as POST /documents/upload.
    return f"{doc.tenant_id}/{Path(doc.file).stem}/{doc.file}"


def sidecar(doc: CorpusDocument) -> dict:
    def attribute(value: dict) -> dict:
        return {"value": value, "includeForEmbedding": False}

    attributes = {
        TENANT_ID_METADATA_KEY: attribute({"type": "STRING", "stringValue": doc.tenant_id}),
        UPLOADED_BY_METADATA_KEY: attribute({"type": "STRING", "stringValue": doc.uploaded_by}),
    }
    if doc.shared_with:  # Bedrock KB rejects an empty STRING_LIST, so omit the key instead.
        attributes[SHARED_WITH_METADATA_KEY] = attribute(
            {"type": "STRING_LIST", "stringListValue": doc.shared_with}
        )
    return {"metadataAttributes": attributes}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="Actually upload and sync")
    args = parser.parse_args()
    if not settings.s3_bucket_name or not settings.bedrock_kb_id:
        print("S3_BUCKET_NAME and BEDROCK_KB_ID must be configured.", file=sys.stderr)
        return 1

    for doc in load_corpus_manifest():
        key = object_key(doc)
        print(f"{'upload' if args.apply else 'would upload'} s3://{settings.s3_bucket_name}/{key}")
        if args.apply:
            s3 = get_s3_client()
            # Sidecar first: a document is never present without its access rules.
            s3.put_object(
                Bucket=settings.s3_bucket_name,
                Key=f"{key}.metadata.json",
                Body=json.dumps(sidecar(doc)),
                ContentType="application/json",
            )
            s3.put_object(
                Bucket=settings.s3_bucket_name,
                Key=key,
                Body=(CORPUS_DIR / doc.file).read_bytes(),
                ContentType="text/markdown",
            )
    if not args.apply:
        print("Dry run. Pass --apply to upload and sync the Knowledge Base.")
        return 0

    print("Syncing the Knowledge Base...")
    result = sync_knowledge_base(settings.bedrock_kb_id)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result["status"] == "COMPLETE" else 1


if __name__ == "__main__":
    sys.exit(main())
