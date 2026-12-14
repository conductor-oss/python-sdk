"""Multipart uploads, for storage backends that accept a file in parts (S3 and Azure
Blob Storage).

One ``MultipartUpload`` sends one file: it starts the upload, sends the parts in
parallel, completes the upload, and aborts it when a part fails or the caller is
interrupted.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import FIRST_EXCEPTION, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Protocol, TypeVar, cast

from conductor.client.file_client import FileStorageError
from conductor.client.http.rest import ApiException
from conductor.client.orkes.file_api import (
    MULTIPART_INIT_PATH,
    MULTIPART_PART_PATH,
    MULTIPART_PATH,
    PART_NUMBER,
    UPLOAD_ID,
    SignedUrl,
    require_url,
    status_of,
)
from conductor.client.orkes.file_transfer import FileTransferAdapter
from conductor.client.orkes.upload_source import UploadSource

MIB = 1024 * 1024
# The same threshold and part size as the Java client.
DEFAULT_THRESHOLD = 100 * MIB
DEFAULT_PART_SIZE = 10 * MIB
DEFAULT_CONCURRENCY = 4
# S3 limits: at most 10,000 parts, and every part but the last at least 5 MiB.
MAX_PARTS = 10_000
MIN_PART_SIZE = 5 * MIB


@dataclass(frozen=True)
class MultipartSettings:
    """When an upload goes in parts, how large each part is, and how many parts
    upload at the same time."""

    threshold: int = DEFAULT_THRESHOLD
    part_size: int = DEFAULT_PART_SIZE
    concurrency: int = DEFAULT_CONCURRENCY

    def __post_init__(self) -> None:
        if self.threshold < 0:
            raise FileStorageError("multipart_threshold must not be negative")
        if self.part_size < MIN_PART_SIZE:
            raise FileStorageError("multipart_part_size must be at least 5 MiB")
        if self.concurrency < 1:
            raise FileStorageError("multipart_concurrency must be at least 1")

    def applies_to(self, size: int) -> bool:
        return size > self.threshold


T = TypeVar("T")


class _Server(Protocol):
    def __call__(
        self,
        method: str,
        path: str,
        workflow_id: Optional[str] = None,
        file_id: Optional[str] = None,
        *,
        path_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]: ...


class _WithRetries(Protocol):
    def __call__(
        self, operation: str, workflow_id: str, file_id: Optional[str], attempt: Callable[[int], T]
    ) -> T: ...


class _Failed(Protocol):
    def __call__(
        self, operation: str, workflow_id: str, file_id: Optional[str], status: Optional[int]
    ) -> FileStorageError: ...


class _CompleteUpload(Protocol):
    def __call__(
        self, workflow_id: str, file_id: str, upload_id: str, part_tokens: List[str]
    ) -> None: ...


@dataclass(frozen=True)
class ServerCalls:
    """What a multipart upload needs from the file client. Server calls, retries,
    errors and logging go through these, so they work the same as for every other
    upload."""

    server: _Server
    with_retries: _WithRetries
    failed: _Failed
    complete_upload: _CompleteUpload
    logger: logging.Logger


class MultipartUpload:
    """Upload one file in parts: initiate, send the parts, complete, or abort on failure."""

    def __init__(
        self,
        calls: ServerCalls,
        settings: MultipartSettings,
        workflow_id: str,
        file_id: str,
        adapter: FileTransferAdapter,
    ):
        self._calls = calls
        self._settings = settings
        self._workflow_id = workflow_id
        self._file_id = file_id
        self._adapter = adapter

    def run(self, source: UploadSource, size: int) -> None:
        part_count = (size - 1) // self._settings.part_size + 1
        if part_count > MAX_PARTS:
            raise FileStorageError(
                f"Multipart upload exceeds the maximum of {MAX_PARTS} parts; "
                "use a larger multipart_part_size"
            )
        upload_id = self._initiate()
        try:
            tokens = self._upload_parts(upload_id, source, size, part_count)
            self._calls.complete_upload(self._workflow_id, self._file_id, upload_id, tokens)
        except BaseException as e:
            # Also on Ctrl-C, so an interrupted upload does not leave its parts behind.
            self._abort(upload_id, reason=type(e).__name__)
            raise

    def _initiate(self) -> str:
        try:
            data = self._calls.server(
                "POST", MULTIPART_INIT_PATH, self._workflow_id, self._file_id
            )
        except ApiException as e:
            raise self._calls.failed(
                "Multipart initiation", self._workflow_id, self._file_id, status_of(e)
            ) from e
        upload_id = (data or {}).get(UPLOAD_ID)
        if not upload_id:
            raise FileStorageError("Server did not return a multipart upload ID")
        return upload_id

    def _upload_parts(
        self, upload_id: str, source: UploadSource, size: int, part_count: int
    ) -> List[str]:
        """Upload every part, up to ``concurrency`` at a time, and return their tokens in
        part order. The first part that fails for good stops the parts not started yet
        and is raised once the running parts finish."""
        part_size = self._settings.part_size
        failed = threading.Event()

        def upload(number: int) -> Optional[str]:
            if failed.is_set():
                return None
            try:
                # Each worker reads its own part, so only the running parts are in memory.
                offset = (number - 1) * part_size
                body = source.read_part(offset, min(part_size, size - offset))
                return self._upload_part(upload_id, number, body)
            except BaseException:
                failed.set()
                raise

        workers = min(self._settings.concurrency, part_count)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="file-upload") as pool:
            futures = [pool.submit(upload, number) for number in range(1, part_count + 1)]
            try:
                done, _ = wait(futures, return_when=FIRST_EXCEPTION)
            except BaseException:
                # Interrupted, for example by Ctrl-C.
                _stop_pending(futures, failed)
                raise
            error = None
            for future in futures:
                if future in done and future.exception() is not None:
                    error = future.exception()
                    break
            if error is not None:
                _stop_pending(futures, failed)
                raise error
        tokens = [future.result() for future in futures]
        if any(token is None for token in tokens):
            raise FileStorageError("A multipart part was skipped without a failure")
        return cast(List[str], tokens)

    def _upload_part(self, upload_id: str, number: int, body: bytes) -> str:
        def attempt(_: int) -> str:
            # Every attempt asks for a fresh URL, because the last one may have expired.
            data = self._calls.server(
                "GET",
                MULTIPART_PART_PATH,
                self._workflow_id,
                self._file_id,
                path_params={UPLOAD_ID: upload_id, PART_NUMBER: number},
            )
            url = require_url((data or {}).get(SignedUrl.UPLOAD.field), SignedUrl.UPLOAD)
            try:
                return self._adapter.upload_part(url, body, number)
            except FileStorageError as e:
                # Not retried, so _with_retries does not log it. A part without an ETag.
                self._calls.logger.error(
                    "Multipart part upload failed: %s; workflow_id=%s file_id=%s part=%d",
                    e,
                    self._workflow_id,
                    self._file_id,
                    number,
                )
                raise

        return self._calls.with_retries(
            f"Multipart part {number} upload", self._workflow_id, self._file_id, attempt
        )

    def _abort(self, upload_id: str, reason: str) -> None:
        """Best effort: a failed abort must not hide the failure that caused it."""
        logger = self._calls.logger
        # No upload ID in the log: on some backends it is a signed URL.
        logger.warning(
            "Aborting multipart upload after %s; workflow_id=%s file_id=%s",
            reason,
            self._workflow_id,
            self._file_id,
        )
        try:
            self._calls.server(
                "DELETE",
                MULTIPART_PATH,
                self._workflow_id,
                self._file_id,
                path_params={UPLOAD_ID: upload_id},
            )
        except Exception as e:
            logger.warning(
                "Multipart abort failed with status %s; workflow_id=%s file_id=%s",
                status_of(e),
                self._workflow_id,
                self._file_id,
                exc_info=e,
            )


def _stop_pending(futures: List[Future], failed: threading.Event) -> None:
    """Stop the parts not started yet. Without this, leaving the pool would wait for
    every one of them."""
    failed.set()
    for future in futures:
        future.cancel()
