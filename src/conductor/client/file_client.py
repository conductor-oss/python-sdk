"""Client contract for Conductor file storage (``/api/files``).

Workflows exchange files as opaque handles of the form ``conductor://file/<id>``.
The server stores file records and enforces workflow ownership; the configured
backend (``conductor``, ``s3``, ``azure-blob`` or ``gcs``) stores the bytes.
Workers upload and download through short-lived URLs the server issues, so they
need no storage credentials.

This module holds the contract and its models. The implementation is
:class:`conductor.client.orkes.orkes_file_client.OrkesFileClient`.

Example::

    from conductor.client.orkes_clients import OrkesClients

    files = OrkesClients(configuration).get_file_client()
    handle = files.upload(workflow_id, "report.pdf")
    files.download(workflow_id, handle, "/tmp/report.pdf")
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Union

FILE_HANDLE_PREFIX = "conductor://file/"
MAX_SEARCH_SIZE = 5000  # the server rejects a larger page with 400
UPLOAD_STATUS_UPLOADED = "UPLOADED"


class FileStorageError(Exception):
    """A file operation failed. The message never contains a signed URL.

    ``status`` is the HTTP status of the failed request, when there was one.
    """

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class FileUploadOptions:
    """Optional metadata recorded with an upload."""

    file_name: Optional[str] = None
    content_type: Optional[str] = None
    task_id: Optional[str] = None

    def to_request(self, workflow_id: str) -> Dict[str, Any]:
        """The body of ``POST /api/files``."""
        return {
            "workflowId": workflow_id,
            "fileName": self.file_name,
            "contentType": self.content_type,
            "taskId": self.task_id,
        }


@dataclass(frozen=True)
class FileMetadata:
    """Server-side metadata for an uploaded file."""

    file_handle_id: str
    file_name: Optional[str] = None
    content_type: Optional[str] = None
    file_size: Optional[int] = None
    content_hash: Optional[str] = None
    storage_type: Optional[str] = None
    upload_status: Optional[str] = None
    workflow_id: Optional[str] = None
    task_id: Optional[str] = None
    created_at: Optional[int] = None
    updated_at: Optional[int] = None

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FileMetadata":
        if not data.get("fileHandleId"):
            raise FileStorageError("Server returned file metadata without a fileHandleId")
        return cls(
            file_handle_id=data["fileHandleId"],
            file_name=data.get("fileName"),
            content_type=data.get("contentType"),
            file_size=data.get("fileSize"),
            content_hash=data.get("contentHash"),
            storage_type=data.get("storageType"),
            upload_status=data.get("uploadStatus"),
            workflow_id=data.get("workflowId"),
            task_id=data.get("taskId"),
            created_at=data.get("createdAt"),
            updated_at=data.get("updatedAt"),
        )


@dataclass(frozen=True)
class FileList:
    """One page of a file search. ``total_hits`` counts every file, not only this page."""

    total_hits: int
    results: List[FileMetadata]

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "FileList":
        data = data or {}
        return cls(
            total_hits=data.get("totalHits") or 0,
            results=[FileMetadata.from_dict(f) for f in data.get("results") or []],
        )


class FileClient(ABC):
    """Upload, download and inspect files owned by workflow executions.

    Every method raises :class:`FileStorageError` when it fails.
    """

    @abstractmethod
    def upload(
        self,
        workflow_id: str,
        source: Union[str, os.PathLike],
        options: Optional[FileUploadOptions] = None,
    ) -> str:
        """Upload a local file and return its ``conductor://file/<id>`` handle.

        The file streams from disk. A large file that goes in parts holds only the parts
        being sent in memory, so the whole file is never held in memory.
        """

    @abstractmethod
    def upload_bytes(self, workflow_id: str, data: bytes, options: FileUploadOptions) -> str:
        """Upload in-memory content. ``options.file_name`` is required. Large content goes
        in parts when the storage backend supports it."""

    @abstractmethod
    def download(
        self, workflow_id: str, file_handle_id: str, destination: Union[str, os.PathLike]
    ) -> Path:
        """Download a file to *destination*, replacing it only after a complete transfer.

        The content streams into a temporary file next to *destination*, so a large
        file is never held in memory.
        """

    @abstractmethod
    def download_bytes(self, workflow_id: str, file_handle_id: str) -> bytes:
        """Download a file's content into memory.

        The whole file is held in memory. For a large file, use :meth:`download`,
        which streams it to disk.
        """

    @abstractmethod
    def get_metadata(self, workflow_id: str, file_handle_id: str) -> FileMetadata:
        """Return metadata for a file visible to *workflow_id*'s workflow family."""

    @abstractmethod
    def search_files(self, workflow_id: str, start: int = 0, size: int = 100) -> FileList:
        """Return one page of the uploaded files that *workflow_id* owns.

        Files of other workflows, such as sub-workflows, are not included. Files are
        ordered oldest first. *size* must not exceed 5000, the server's largest page.
        A *size* of 0 returns no files, only ``total_hits``.
        """

    @abstractmethod
    def iter_files(self, workflow_id: str, page_size: int = 100) -> Iterator[FileMetadata]:
        """Yield every uploaded file that *workflow_id* owns, page by page.

        The arguments are checked at the call, before the first page is read.
        """

    def close(self) -> None:
        """Release the connections the client holds. The client stays usable.

        A client that lives as long as the process does not need this. The default
        holds nothing, so it does nothing.
        """
        return

    def __enter__(self) -> "FileClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


__all__ = [
    "FILE_HANDLE_PREFIX",
    "MAX_SEARCH_SIZE",
    "UPLOAD_STATUS_UPLOADED",
    "FileClient",
    "FileList",
    "FileMetadata",
    "FileStorageError",
    "FileUploadOptions",
]
