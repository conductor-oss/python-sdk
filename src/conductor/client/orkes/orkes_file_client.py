"""Conductor file storage client, a port of the Java SDK ``FileClient``.

It covers single-request uploads, downloads, metadata and search. Multipart
uploads, which only S3 and Azure Blob Storage support, are not implemented yet;
every backend accepts a single-request upload.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Tuple, TypeVar, Union

import requests

from conductor.client.configuration.configuration import Configuration
from conductor.client.file_client import (
    FILE_HANDLE_PREFIX,
    MAX_SEARCH_SIZE,
    UPLOAD_STATUS_UPLOADED,
    FileClient,
    FileList,
    FileMetadata,
    FileStorageError,
    FileUploadOptions,
)
from conductor.client.http.rest import ApiException
from conductor.client.orkes.file_transfer import (
    AzureBlobTransferAdapter,
    FileTransferAdapter,
    HttpFileTransferAdapter,
    SignedUrlTransfer,
    TransferError,
)
from conductor.client.orkes.orkes_base_client import OrkesBaseClient

_MAX_FILENAME_LENGTH = 255
_FILE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,255}")
_UNSAFE_FILENAME = re.compile(r'[\x00-\x1f:*?"<>|/\\]')
_DEFAULT_CONTENT_TYPE = "application/octet-stream"
_AUTH_SETTINGS = ("api_key",)
_FILE_PATH = "/files/{workflowId}/{fileId}"
# Statuses worth retrying. A signed URL may have expired (401/403); each retry
# asks the server for a fresh one.
_RETRYABLE_TRANSFER_STATUSES = frozenset({401, 403, 408, 425, 429})
_RETRYABLE_SERVER_STATUSES = frozenset({0, 408, 425, 429})
_BACKOFF_MAX_SECONDS = 5.0
_SERVER_ERROR = 500
_CONFLICT = 409

T = TypeVar("T")

AdapterFactory = Callable[[SignedUrlTransfer], FileTransferAdapter]
_DEFAULT_ADAPTERS: Mapping[str, AdapterFactory] = MappingProxyType(
    {AzureBlobTransferAdapter.STORAGE_TYPE: AzureBlobTransferAdapter}
)


class _SignedUrl(Enum):
    """A signed URL the server issues: its endpoint path and its response field."""

    UPLOAD = ("upload-url", "uploadUrl")
    DOWNLOAD = ("download-url", "downloadUrl")

    def __init__(self, path: str, field: str):
        self.path = path
        self.field = field


class OrkesFileClient(OrkesBaseClient, FileClient):
    """Server calls go through the shared ``ApiClient``, so authentication is the same
    as every other client. Transfers to the issued URLs go through a storage adapter
    and carry no Conductor credentials.

    *backoff_seconds* is the wait before the first retry. Each later retry waits twice
    as long, up to 5 seconds, so a 429 or 503 has time to clear.

    *session_factory* makes the ``requests.Session`` for transfers. It is called once
    per thread that uses the client.

    *adapters* maps a storage type, such as ``AZURE_BLOB``, to a function that builds
    the adapter for that backend from the client's ``SignedUrlTransfer``. It adds to or
    replaces the built-in adapters. Other storage types use a plain signed-URL adapter.
    """

    def __init__(
        self,
        configuration: Optional[Configuration] = None,
        *,
        retry_count: int = 3,
        timeout: float = 60.0,
        backoff_seconds: float = 0.2,
        session_factory: Callable[[], requests.Session] = requests.Session,
        adapters: Optional[Mapping[str, AdapterFactory]] = None,
    ):
        if retry_count < 0:
            raise FileStorageError("retry_count must not be negative")
        if timeout <= 0:
            raise FileStorageError("timeout must be positive")
        if backoff_seconds < 0:
            raise FileStorageError("backoff_seconds must not be negative")
        super().__init__(configuration or Configuration())
        self._retry_count = retry_count
        self._backoff_seconds = backoff_seconds
        self._http = SignedUrlTransfer(timeout, session_factory)
        self._default_adapter: FileTransferAdapter = HttpFileTransferAdapter(self._http)
        factories = {**_DEFAULT_ADAPTERS, **{_storage_key(k): v for k, v in (adapters or {}).items()}}
        self._adapters: Dict[str, FileTransferAdapter] = {
            storage_type: make(self._http) for storage_type, make in factories.items()
        }

    def close(self) -> None:
        """Close the transfer connections that every thread opened through this client."""
        self._http.close()

    # ── public API ───────────────────────────────────────────────────────

    def upload(
        self,
        workflow_id: str,
        source: Union[str, os.PathLike],
        options: Optional[FileUploadOptions] = None,
    ) -> str:
        _validate_workflow_id(workflow_id)
        path = Path(source)
        if not path.is_file() or not os.access(path, os.R_OK):
            raise FileStorageError("Upload source must be a readable regular file")
        resolved = _resolve_options(options, default_name=path.name)
        return self._upload(workflow_id, resolved, path)

    def upload_bytes(self, workflow_id: str, data: bytes, options: FileUploadOptions) -> str:
        _validate_workflow_id(workflow_id)
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise FileStorageError("Upload data must be bytes")
        if options is None or not options.file_name:
            raise FileStorageError("A filename is required when uploading bytes")
        resolved = _resolve_options(options, default_name=None)
        return self._upload(workflow_id, resolved, bytes(data))

    def download(
        self, workflow_id: str, file_handle_id: str, destination: Union[str, os.PathLike]
    ) -> Path:
        _validate_workflow_id(workflow_id)
        file_id = _to_file_id(file_handle_id)
        target = _validate_destination(destination)
        adapter = self._adapter_for_file("File download", workflow_id, file_id)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                prefix=f".{target.name}.", suffix=".part", dir=str(target.parent)
            )
            os.close(fd)
        except OSError as e:
            raise FileStorageError("Download destination is not writable") from e

        def attempt(_: int) -> None:
            url = self._issued_url(workflow_id, file_id, _SignedUrl.DOWNLOAD)
            with open(temporary, "wb") as out:
                adapter.download(url, out)

        try:
            self._with_retries("File download", workflow_id, file_id, attempt)
            os.replace(temporary, target)
        except OSError as e:
            raise FileStorageError("File download failed") from e
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return target

    def download_bytes(self, workflow_id: str, file_handle_id: str) -> bytes:
        _validate_workflow_id(workflow_id)
        file_id = _to_file_id(file_handle_id)
        adapter = self._adapter_for_file("File download", workflow_id, file_id)

        def attempt(_: int) -> bytes:
            return adapter.download_bytes(self._issued_url(workflow_id, file_id, _SignedUrl.DOWNLOAD))

        return self._with_retries("File download", workflow_id, file_id, attempt)

    def get_metadata(self, workflow_id: str, file_handle_id: str) -> FileMetadata:
        _validate_workflow_id(workflow_id)
        file_id = _to_file_id(file_handle_id)
        return self._read_metadata("File metadata", workflow_id, file_id)

    def search_files(self, workflow_id: str, start: int = 0, size: int = 100) -> FileList:
        _validate_workflow_id(workflow_id)
        if start < 0 or size < 0:
            raise FileStorageError("start and size must not be negative")
        if size > MAX_SEARCH_SIZE:
            raise FileStorageError(f"size must not exceed {MAX_SEARCH_SIZE}")
        query = [("start", start), ("size", size)]
        data = self._with_retries(
            "File search",
            workflow_id,
            None,
            lambda _: self._server("GET", "/files/{workflowId}/search", workflow_id, query=query),
        )
        data = data or {}
        return FileList(
            total_hits=data.get("totalHits") or 0,
            results=[FileMetadata.from_dict(f) for f in data.get("results") or []],
        )

    def iter_files(self, workflow_id: str, page_size: int = 100) -> Iterator[FileMetadata]:
        _validate_workflow_id(workflow_id)
        if not 0 < page_size <= MAX_SEARCH_SIZE:
            raise FileStorageError(f"page_size must be between 1 and {MAX_SEARCH_SIZE}")
        return self._iter_files(workflow_id, page_size)

    def _iter_files(self, workflow_id: str, page_size: int) -> Iterator[FileMetadata]:
        start = 0
        while True:
            page = self.search_files(workflow_id, start, page_size)
            yield from page.results
            start += len(page.results)
            if not page.results or start >= page.total_hits:
                return

    # ── upload internals ─────────────────────────────────────────────────

    def _upload(
        self, workflow_id: str, options: FileUploadOptions, source: Union[Path, bytes]
    ) -> str:
        created, upload_url = self._create_file(workflow_id, options)
        file_id = _to_file_id(created.file_handle_id)
        adapter = self._adapter(created.storage_type)

        def attempt(n: int) -> None:
            # A retry asks for a fresh URL, because the last one may have expired.
            url = upload_url if n == 0 else self._issued_url(workflow_id, file_id, _SignedUrl.UPLOAD)
            self._put(adapter, url, source)

        self._with_retries("File upload", workflow_id, file_id, attempt)
        self._complete_upload(workflow_id, file_id)
        return created.file_handle_id

    def _create_file(
        self, workflow_id: str, options: FileUploadOptions
    ) -> Tuple[FileMetadata, str]:
        """Create the file record. Returns its metadata and the first upload URL."""
        body = _create_file_body(workflow_id, options)
        try:
            data = self._server("POST", "/files", body=body)
        except ApiException as e:
            raise self._failed("File creation", workflow_id, None, _status_of(e)) from e
        if not data:
            raise FileStorageError("Server returned an empty file creation response")
        upload_url = _require_url(data.get(_SignedUrl.UPLOAD.field), _SignedUrl.UPLOAD)
        return FileMetadata.from_dict(data), upload_url

    @staticmethod
    def _put(adapter: FileTransferAdapter, url: str, source: Union[Path, bytes]) -> None:
        if isinstance(source, bytes):
            adapter.upload(url, source)
            return
        # Each attempt reopens the file, so a retry sends it from the start.
        try:
            with open(source, "rb") as f:
                adapter.upload(url, f)
        except OSError as e:
            raise FileStorageError("Unable to read the upload source") from e

    def _complete_upload(self, workflow_id: str, file_id: str) -> None:
        """Confirm the upload, treating an already-confirmed file as success."""
        self._with_retries(
            "Upload completion",
            workflow_id,
            file_id,
            lambda _: self._post_completion(workflow_id, file_id),
        )

    def _post_completion(self, workflow_id: str, file_id: str) -> None:
        try:
            self._server(
                "POST", f"{_FILE_PATH}/upload-complete", workflow_id, file_id
            )
        except ApiException as e:
            # As in the Java client, every retryable failure is checked: a lost
            # response can hide a completion the server applied. The server also
            # answers 409 when the file is already uploaded.
            reconcile = _retryable(e) or _status_of(e) == _CONFLICT
            if reconcile and self._already_uploaded(workflow_id, file_id):
                self.logger.warning(
                    "Upload completion failed with status %s, but the file is already "
                    "uploaded; workflow_id=%s file_id=%s",
                    _status_of(e),
                    workflow_id,
                    file_id,
                    exc_info=e,
                )
                return
            raise

    def _already_uploaded(self, workflow_id: str, file_id: str) -> bool:
        try:
            data = self._server("GET", _FILE_PATH, workflow_id, file_id)
        except ApiException as e:
            self.logger.warning(
                "Could not check whether the upload completed, status %s; workflow_id=%s file_id=%s",
                _status_of(e),
                workflow_id,
                file_id,
                exc_info=e,
            )
            return False
        return bool(data) and FileMetadata.from_dict(data).upload_status == UPLOAD_STATUS_UPLOADED

    # ── download internals ───────────────────────────────────────────────

    def _adapter_for_file(
        self, operation: str, workflow_id: str, file_id: str
    ) -> FileTransferAdapter:
        # The download URL response does not name the backend, so read the
        # file's metadata first, as the Java client does.
        return self._adapter(self._read_metadata(operation, workflow_id, file_id).storage_type)

    def _read_metadata(self, operation: str, workflow_id: str, file_id: str) -> FileMetadata:
        data = self._with_retries(
            operation,
            workflow_id,
            file_id,
            lambda _: self._server("GET", _FILE_PATH, workflow_id, file_id),
        )
        if not data:
            raise FileStorageError("Server returned empty file metadata")
        return FileMetadata.from_dict(data)

    def _issued_url(self, workflow_id: str, file_id: str, kind: _SignedUrl) -> str:
        """Ask the server for a fresh signed URL."""
        data = self._server("GET", f"{_FILE_PATH}/{kind.path}", workflow_id, file_id) or {}
        return _require_url(data.get(kind.field), kind)

    # ── transport ────────────────────────────────────────────────────────

    def _adapter(self, storage_type: Optional[str]) -> FileTransferAdapter:
        return self._adapters.get(_storage_key(storage_type), self._default_adapter)

    def _server(
        self,
        method: str,
        path: str,
        workflow_id: Optional[str] = None,
        file_id: Optional[str] = None,
        body: Optional[Dict[str, Any]] = None,
        query: Optional[List[tuple]] = None,
    ) -> Dict[str, Any]:
        path_params = {}
        if workflow_id is not None:
            path_params["workflowId"] = workflow_id
        if file_id is not None:
            path_params["fileId"] = file_id
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        return self.api_client.call_api(
            path,
            method,
            path_params,
            query or [],
            headers,
            body=body,
            post_params=[],
            files={},
            response_type="object",
            auth_settings=_AUTH_SETTINGS,
            _return_http_data_only=True,
            _preload_content=True,
        )

    def _with_retries(
        self,
        operation: str,
        workflow_id: str,
        file_id: Optional[str],
        attempt: Callable[[int], T],
    ) -> T:
        """Run *attempt* until it succeeds, at most ``retry_count + 1`` times."""
        last: Optional[Exception] = None
        for n in range(self._retry_count + 1):
            try:
                return attempt(n)
            except (TransferError, ApiException) as e:
                if not _retryable(e):
                    raise self._failed(operation, workflow_id, file_id, _status_of(e)) from e
                last = e
            if n < self._retry_count:
                delay = _backoff_delay(self._backoff_seconds, n)
                self._log_retry(operation, workflow_id, file_id, n, _status_of(last), delay=delay)
                time.sleep(delay)
        raise self._failed(
            operation, workflow_id, file_id, _status_of(last), self._retry_count + 1
        ) from last

    # ── logging ──────────────────────────────────────────────────────────
    # Messages carry the operation, ids, attempt and status. Never the signed URL.

    def _log_retry(
        self,
        operation: str,
        workflow_id: str,
        file_id: Optional[str],
        attempt: int,
        status: Optional[int],
        *,
        delay: float,
    ) -> None:
        self.logger.warning(
            "%s failed with status %s on attempt %d of %d, retrying in %.2fs; "
            "workflow_id=%s file_id=%s",
            operation,
            status,
            attempt + 1,
            self._retry_count + 1,
            delay,
            workflow_id,
            file_id,
        )

    def _failed(
        self,
        operation: str,
        workflow_id: str,
        file_id: Optional[str],
        status: Optional[int],
        attempts: Optional[int] = None,
    ) -> FileStorageError:
        message = f"{operation} failed"
        if status:
            message += f" with HTTP {status}"
        if attempts:
            message += f" after {attempts} attempts"
        # A 4xx that was not retried is an answer, such as a missing file, and the
        # caller gets it as an exception. Only exhausted retries and 5xx are errors.
        answered = status is not None and status < _SERVER_ERROR and not attempts
        level = logging.WARNING if answered else logging.ERROR
        self.logger.log(level, "%s; workflow_id=%s file_id=%s", message, workflow_id, file_id)
        return FileStorageError(message, status)


# ── helpers ──────────────────────────────────────────────────────────────


def _retryable(error: Exception) -> bool:
    if isinstance(error, TransferError):
        return _retryable_transfer(error)
    return _retryable_server(error)


def _retryable_transfer(error: TransferError) -> bool:
    return (
        error.status is None
        or error.status in _RETRYABLE_TRANSFER_STATUSES
        or error.status >= _SERVER_ERROR
    )


def _retryable_server(error: ApiException) -> bool:
    status = getattr(error, "status", None) or 0
    return status in _RETRYABLE_SERVER_STATUSES or status >= _SERVER_ERROR


def _status_of(error: Optional[Exception]) -> Optional[int]:
    return getattr(error, "status", None) or None


def _backoff_delay(base_seconds: float, attempt: int) -> float:
    """The wait after failed *attempt* (0-based): doubles each time, capped."""
    return min(base_seconds * 2**attempt, _BACKOFF_MAX_SECONDS)


def _create_file_body(workflow_id: str, options: FileUploadOptions) -> Dict[str, Any]:
    """The body of ``POST /api/files``."""
    return {
        "workflowId": workflow_id,
        "fileName": options.file_name,
        "contentType": options.content_type,
        "taskId": options.task_id,
    }


def _require_url(url: Optional[str], kind: _SignedUrl) -> str:
    if not url:
        raise FileStorageError(f"Server returned an empty {kind.name.lower()} URL response")
    return url


def _storage_key(storage_type: Optional[str]) -> str:
    return (storage_type or "").strip().upper()


def _resolve_options(
    options: Optional[FileUploadOptions], default_name: Optional[str]
) -> FileUploadOptions:
    options = options or FileUploadOptions()
    name = options.file_name or default_name
    _validate_file_name(name)
    return FileUploadOptions(
        file_name=name,
        content_type=options.content_type or _DEFAULT_CONTENT_TYPE,
        task_id=options.task_id,
    )


def _validate_workflow_id(workflow_id: str) -> None:
    if not workflow_id or not str(workflow_id).strip():
        raise FileStorageError("workflow_id is required")


def _validate_file_name(name: Optional[str]) -> None:
    if (
        not name
        or not name.strip()
        or len(name) > _MAX_FILENAME_LENGTH
        or name in (".", "..")
        or _UNSAFE_FILENAME.search(name)
    ):
        raise FileStorageError("Filename is unsafe")


def _validate_destination(destination: Union[str, os.PathLike]) -> Path:
    if destination is None:
        raise FileStorageError("Download destination is required")
    target = Path(destination).absolute()
    if target.exists() and (target.is_symlink() or not target.is_file()):
        raise FileStorageError("Download destination must name a regular file")
    return target


def _to_file_id(file_handle_id: Optional[str]) -> str:
    if not file_handle_id or not file_handle_id.startswith(FILE_HANDLE_PREFIX):
        raise FileStorageError("Malformed file handle")
    file_id = file_handle_id[len(FILE_HANDLE_PREFIX) :]
    if not _FILE_ID_PATTERN.fullmatch(file_id):
        raise FileStorageError("Malformed file handle")
    return file_id
