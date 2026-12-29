"""Short-lived links to an original document, opened at the cited page.

The Knowledge Base doesn't say which page a chunk came from, so the page is
found when the user clicks, by looking for the cited text in the PDF.
"""

from __future__ import annotations

import logging
import re
import threading
from pathlib import PurePosixPath
from urllib.parse import quote

import fitz  # PyMuPDF

from app.core.aws_clients import get_s3_client, get_s3_link_client
from app.core.config import settings
from app.models.context import RequestContext
from app.models.document import DocumentLinkResponse
from app.services.document_store import find_document_key
from app.services.retrieval.authorizer import can_read_document

logger = logging.getLogger(__name__)

# Long enough to load a large PDF, short enough that a forwarded link is soon useless.
LINK_LIFETIME_SECONDS = 300
# The Knowledge Base extracts text differently from PyMuPDF, so a match is never
# exact: a page counts if it has at least this share of the excerpt's phrases.
MIN_PAGE_MATCH = 0.5
_PHRASE_WORDS = 3

_pdf_lock = threading.Lock()  # PyMuPDF is not thread-safe


def _phrases(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"\w+", text.casefold())
    size = min(_PHRASE_WORDS, len(words))
    return {tuple(words[i : i + size]) for i in range(len(words) - size + 1)} if size else set()


def find_page(pdf: bytes, excerpt: str) -> int | None:
    """The 1-based page that contains most of the excerpt, or None if no page has enough of it."""
    if excerpt.endswith("…"):  # cut off, maybe within a word (see chat._excerpt)
        excerpt = excerpt[:-1].rpartition(" ")[0]
    wanted = _phrases(excerpt)
    if not wanted:
        return None
    best_page, best_share = None, 0.0
    with _pdf_lock, fitz.open(stream=pdf, filetype="pdf") as document:
        for number, page in enumerate(document, start=1):
            share = len(wanted & _phrases(page.get_text())) / len(wanted)
            if share > best_share:
                best_page, best_share = number, share
            if share == 1:
                break
    return best_page if best_share >= MIN_PAGE_MATCH else None


def _find_page_in_s3(key: str, excerpt: str) -> int | None:
    """Never raises: opening the document at its first page is still useful."""
    try:
        pdf = get_s3_client().get_object(Bucket=settings.s3_bucket_name, Key=key)["Body"].read()
        return find_page(pdf, excerpt)
    except Exception:  # PyMuPDF raises many types for damaged or encrypted files
        logger.warning("The cited page couldn't be found in %s", key, exc_info=True)
        return None


def create_link(context: RequestContext, document_id: str, excerpt: str) -> DocumentLinkResponse | None:
    """None if the document is gone or this user may not read it; the caller must not say which."""
    key = find_document_key(context.tenant_id, document_id)
    # Checked now, not when the answer was written: the share may have been revoked since.
    if key is None or not can_read_document(key, context):
        return None

    url, is_pdf = _presigned_url(settings.s3_bucket_name, key)
    page = _find_page_in_s3(key, excerpt) if is_pdf and excerpt else None
    return DocumentLinkResponse(url=f"{url}#page={page}" if page else url, page=page, is_download=not is_pdf)


def create_version_link(archive_key: str) -> DocumentLinkResponse:
    """For an earlier version. The caller checks access: only admins may open one."""
    url, is_pdf = _presigned_url(settings.s3_versions_bucket_name, archive_key)
    return DocumentLinkResponse(url=url, page=None, is_download=not is_pdf)


def _presigned_url(bucket: str, key: str) -> tuple[str, bool]:
    """(link, whether the file is a PDF)"""
    filename = PurePosixPath(key).name
    is_pdf = filename.lower().endswith(".pdf")
    url = get_s3_link_client().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": bucket,
            "Key": key,
            # Set here because the stored type is whatever the uploader's browser
            # sent: a file named .pdf must never open as a web page.
            "ResponseContentType": "application/pdf" if is_pdf else "application/octet-stream",
            "ResponseContentDisposition": f"{'inline' if is_pdf else 'attachment'}; filename*=UTF-8''{quote(filename, safe='')}",
        },
        ExpiresIn=LINK_LIFETIME_SECONDS,
    )
    return url, is_pdf
