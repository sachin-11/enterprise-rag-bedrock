"""Read-only access to the Google Drive folders shared with this app's service account."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass

import httpx
import jwt

from app.core.config import settings

_TOKEN_URL = "https://oauth2.googleapis.com/token"
_FILES_URL = "https://www.googleapis.com/drive/v3/files"
_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
_FOLDER = "application/vnd.google-apps.folder"
_GOOGLE_DOC = "application/vnd.google-apps.document"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_EXTENSIONS = {"application/pdf": ".pdf", _DOCX: ".docx", _GOOGLE_DOC: ".docx"}
_FOLDER_ID = re.compile(r"(?:^|/folders/|[?&]id=)([A-Za-z0-9_-]{10,128})(?:$|[/?&#])")

_transport: httpx.BaseTransport | None = None  # replaced in tests


class DriveError(Exception):
    """Google Drive couldn't be read. The message is for the admin."""


class DriveNotFoundError(DriveError):
    """The file or folder doesn't exist, or isn't shared with the service account."""


@dataclass(frozen=True)
class DriveItem:
    file_id: str
    name: str
    mime_type: str
    size: int
    revision: str  # changes whenever the content does

    @property
    def is_supported(self) -> bool:
        return self.mime_type in _EXTENSIONS

    @property
    def content_type(self) -> str:
        return _DOCX if self.mime_type == _GOOGLE_DOC else self.mime_type

    @property
    def filename(self) -> str:
        """Safe as the last part of an S3 key, with the extension the app expects."""
        name = re.sub(r"[/\\\x00-\x1f\x7f]", "_", self.name).strip() or "Untitled"
        extension = _EXTENSIONS.get(self.mime_type, "")
        if extension and name.lower().endswith(extension):
            name = name[: -len(extension)]
        return name[:150] + extension


def parse_folder_id(url: str) -> str | None:
    match = _FOLDER_ID.search(url.strip())
    return match[1] if match else None


def account_email() -> str:
    return _account()["client_email"]


def _account() -> dict:
    return json.loads(settings.google_service_account_json)


class DriveClient:
    """Use as a context manager, for one sync: its access token lasts an hour."""

    def __init__(self) -> None:
        self._http = httpx.Client(transport=_transport, timeout=60)
        self._token: str | None = None

    def __enter__(self) -> DriveClient:
        return self

    def __exit__(self, *_) -> None:
        self._http.close()

    def folder(self, folder_id: str) -> tuple[str, str]:
        """(name, description)"""
        found = self._get(f"/{folder_id}", fields="name,description,mimeType,trashed").json()
        if found["mimeType"] != _FOLDER or found.get("trashed"):
            raise DriveNotFoundError("This link isn't to a Google Drive folder.")
        return found["name"], found.get("description", "")

    def list_folder(self, folder_id: str) -> list[DriveItem]:
        """Every file directly in the folder. Raises rather than return only some of them."""
        items: list[DriveItem] = []
        params = {
            "q": f"'{folder_id}' in parents and trashed = false and mimeType != '{_FOLDER}'",
            "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType,size,md5Checksum,modifiedTime)",
            "pageSize": "1000",
            # Covers shared drives too, and says so if it couldn't search everything.
            "corpora": "allDrives",
            "includeItemsFromAllDrives": "true",
        }
        while True:
            page = self._get("", **params).json()
            if page.get("incompleteSearch"):
                raise DriveError("Google Drive returned only part of the folder.")
            for f in page["files"]:
                items.append(
                    DriveItem(
                        f["id"], f["name"], f["mimeType"], int(f.get("size", 0)), f.get("md5Checksum") or f["modifiedTime"]
                    )
                )
            if not page.get("nextPageToken"):
                return items
            params["pageToken"] = page["nextPageToken"]

    def download(self, item: DriveItem) -> bytes:
        if item.mime_type == _GOOGLE_DOC:
            return self._get(f"/{item.file_id}/export", mimeType=_DOCX).content
        return self._get(f"/{item.file_id}", alt="media").content

    def _get(self, path: str, **params: str) -> httpx.Response:
        try:
            if self._token is None:
                self._token = self._fetch_token()
            if not path.endswith("/export"):
                params["supportsAllDrives"] = "true"
            response = self._http.get(
                _FILES_URL + path, params=params, headers={"Authorization": f"Bearer {self._token}"}
            )
            if response.status_code == 404:
                raise DriveNotFoundError("Google Drive has no such item, or it isn't shared with this app.")
            response.raise_for_status()
            return response
        except httpx.HTTPError as exc:
            raise DriveError("Google Drive couldn't be read.") from exc

    def _fetch_token(self) -> str:
        account = _account()
        now = int(time.time())
        claims = {"iss": account["client_email"], "scope": _SCOPE, "aud": _TOKEN_URL, "iat": now, "exp": now + 3600}
        response = self._http.post(
            _TOKEN_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": jwt.encode(claims, account["private_key"], algorithm="RS256"),
            },
        )
        response.raise_for_status()
        return response.json()["access_token"]
