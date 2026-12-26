"""Paths, path parameters and response fields of the Conductor file API (``/api/files``).

Every module of the file client reads these names from here, so a path and the
parameters it names cannot drift apart.
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from conductor.client.file_client import FileStorageError

WORKFLOW_ID = "workflowId"
FILE_ID = "fileId"
UPLOAD_ID = "uploadId"
PART_NUMBER = "partNumber"
PART_ETAGS = "partETags"

FILES_PATH = "/files"
SEARCH_PATH = f"{FILES_PATH}/{{{WORKFLOW_ID}}}/search"
FILE_PATH = f"{FILES_PATH}/{{{WORKFLOW_ID}}}/{{{FILE_ID}}}"
UPLOAD_COMPLETE_PATH = f"{FILE_PATH}/upload-complete"
MULTIPART_INIT_PATH = f"{FILE_PATH}/multipart"
MULTIPART_PATH = f"{MULTIPART_INIT_PATH}/{{{UPLOAD_ID}}}"
MULTIPART_PART_PATH = f"{MULTIPART_PATH}/part/{{{PART_NUMBER}}}"
MULTIPART_COMPLETE_PATH = f"{MULTIPART_PATH}/complete"


class SignedUrl(Enum):
    """A signed URL the server issues: its endpoint path and its response field."""

    UPLOAD = ("upload-url", "uploadUrl")
    DOWNLOAD = ("download-url", "downloadUrl")

    def __init__(self, path: str, field: str):
        self.path = path
        self.field = field


def require_url(url: Optional[str], kind: SignedUrl) -> str:
    if not url:
        raise FileStorageError(f"Server returned an empty {kind.name.lower()} URL response")
    return url


def status_of(error: Optional[Exception]) -> Optional[int]:
    """The HTTP status of a server or transfer error, if it has one."""
    return getattr(error, "status", None)
