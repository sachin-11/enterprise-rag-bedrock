"""Uploads the public demo's sample documents and syncs the Knowledge Base.

They are the made-up Nimbus Robotics policies from eval/corpus, as PDFs, and the
spreadsheets in eval/tables. IDs are fixed, so re-running overwrites the same
objects, and it writes only under the demo organization's prefix. Without --apply it only prints what it would do.

Run it from a checkout: the Docker image doesn't contain eval/corpus/*.md.

Usage:
    poetry run python scripts/seed_demo.py
    poetry run python scripts/seed_demo.py --apply
"""

from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

import fitz  # PyMuPDF

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import settings  # noqa: E402
from app.evaluation.dataset import CORPUS_DIR  # noqa: E402
from app.models.context import DEMO_TENANT_ID  # noqa: E402
from app.services.bedrock_kb_service import sync_knowledge_base  # noqa: E402
from app.services.demo_service import VISITORS_ACCESS_ID  # noqa: E402
from app.services.document_store import create_document  # noqa: E402
from app.services.table_service import is_table_file  # noqa: E402

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_CSS = "body {font-family: sans-serif; font-size: 11pt} h1 {font-size: 18pt} h2 {font-size: 13pt}"


@dataclass(frozen=True)
class DemoDocument:
    source: str
    filename: str
    is_shared: bool = True

    @property
    def document_id(self) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{DEMO_TENANT_ID}/{self.source}"))


DOCUMENTS = [
    DemoDocument("pto-and-leave.md", "PTO and Leave Policy.pdf"),
    DemoDocument("hybrid-work.md", "Hybrid Work Policy.pdf"),
    DemoDocument("expense-policy.md", "Expense Policy.pdf"),
    DemoDocument("travel-policy-2026.md", "Travel Policy 2026.pdf"),
    DemoDocument("it-equipment.md", "IT Equipment Guide.pdf"),
    DemoDocument("security-policy.md", "Information Security Policy.pdf"),
    DemoDocument("data-retention.md", "Data Retention Policy.pdf"),
    # Visitors can't read this one, so asking about salaries shows the access check.
    DemoDocument("compensation-bands-confidential.md", "Compensation Bands (HR only).pdf", is_shared=False),
    DemoDocument("robot-sales-2026.csv", "Robot Sales 2026.csv"),
    DemoDocument("travel-expenses-2026.xlsx", "Travel Expenses 2026.xlsx"),
]
TABLES_DIR = CORPUS_DIR.parent / "tables"


def to_pdf(markdown: str) -> bytes:
    """Handles what the sample documents use: headings and paragraphs."""
    blocks = []
    for line in filter(None, (line.strip() for line in markdown.splitlines())):
        level = len(line) - len(line.lstrip("#"))
        tag = f"h{level}" if level else "p"
        # Splitting the text after each "f" prevents joined letters such as "ﬁ",
        # which would be indexed as one character and break words for search.
        text = html.escape(line.lstrip("#").strip()).replace("f", "<span>f</span>")
        blocks.append(f"<{tag}>{text}</{tag}>")
    page = fitz.paper_rect("a4")
    story = fitz.Story("".join(blocks), user_css=_CSS)
    output = io.BytesIO()
    writer = fitz.DocumentWriter(output)
    has_more = True
    while has_more:
        device = writer.begin_page(page)
        has_more, _ = story.place(page + (60, 60, -60, -60))
        story.draw(device)
        writer.end_page()
    writer.close()
    return output.getvalue()


def file_contents(document: DemoDocument) -> tuple[bytes, str]:
    """(contents, content type)"""
    if is_table_file(document.filename):
        content_type = "text/csv" if document.filename.endswith(".csv") else XLSX_TYPE
        return (TABLES_DIR / document.source).read_bytes(), content_type
    return to_pdf((CORPUS_DIR / document.source).read_text(encoding="utf-8")), "application/pdf"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="Actually upload and sync")
    args = parser.parse_args()
    if not settings.s3_bucket_name or not settings.bedrock_kb_id:
        print("S3_BUCKET_NAME and BEDROCK_KB_ID must be configured.", file=sys.stderr)
        return 1

    for document in DOCUMENTS:
        contents, content_type = file_contents(document)
        print(
            f"{'upload' if args.apply else 'would upload'} s3://{settings.s3_bucket_name}/{DEMO_TENANT_ID}/"
            f"{document.document_id}/{document.filename} ({'visitors' if document.is_shared else 'not shared'})"
        )
        if args.apply:
            create_document(
                DEMO_TENANT_ID,
                document.document_id,
                document.filename,
                contents,
                content_type,
                hashlib.sha256(contents).hexdigest(),
                uploaded_by="demo-admin",
                shared_with=[VISITORS_ACCESS_ID] if document.is_shared else [],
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
