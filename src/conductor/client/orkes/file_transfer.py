"""Transfers to the signed URLs that the Conductor server issues for file storage.

The server chooses where the bytes live; these classes only move them. Each
storage backend that needs its own rules gets an adapter, so a backend rule never
becomes a branch in the client. Transfers carry no Conductor credentials.
"""

from __future__ import annotations

import base64
import threading
import weakref
from abc import ABC, abstractmethod
from typing import BinaryIO, Callable, Dict, Optional, Union
from urllib.parse import quote

import requests
from requests.structures import CaseInsensitiveDict
from requests.utils import super_len

from conductor.client.file_client import FileStorageError

UploadBody = Union[bytes, BinaryIO]

_HTTP_OK_MIN, _HTTP_OK_MAX = 200, 300
_DOWNLOAD_CHUNK = 1024 * 1024


class TransferError(Exception):
    """One transfer failed. The message never contains the signed URL."""

    def __init__(self, status: Optional[int] = None):
        super().__init__("Transfer failed" + (f" with HTTP {status}" if status else ""))
        self.status = status


class SignedUrlTransfer:
    """Sends one request to a signed URL.

    Each thread gets its own ``requests.Session``: workers share one client across
    threads, and ``requests`` does not promise that a session is safe to share.
    """

    def __init__(
        self,
        timeout: float,
        session_factory: Callable[[], requests.Session] = requests.Session,
    ):
        self._timeout = timeout
        self._session_factory = session_factory
        self._local = threading.local()
        # Weak, so the session of a finished thread is freed without waiting for close().
        self._sessions: "weakref.WeakSet[requests.Session]" = weakref.WeakSet()
        self._lock = threading.Lock()

    def put(self, url: str, body: UploadBody, headers: Dict[str, str]) -> CaseInsensitiveDict:
        """Send *body* and return the response headers."""
        if not isinstance(body, bytes) and super_len(body) == 0:
            # requests sends a zero-length stream chunked, without the
            # Content-Length that signed PUT URLs require.
            body = b""
        with self._send("PUT", url, body, headers, stream=False) as response:
            return response.headers

    def get_bytes(self, url: str) -> bytes:
        with self._send("GET", url, None, {}, stream=False) as response:
            return response.content

    def get_to(self, url: str, out: BinaryIO) -> None:
        with self._send("GET", url, None, {}, stream=True) as response:
            try:
                for chunk in response.iter_content(_DOWNLOAD_CHUNK):
                    out.write(chunk)
            except requests.RequestException:
                # A broken stream is a transfer failure, retried like any other.
                raise TransferError from None

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = self._session_factory()
            self._local.session = session
            with self._lock:
                self._sessions.add(session)
        return session

    def close(self) -> None:
        """Close the connections of every thread's session. A later transfer reconnects."""
        with self._lock:
            sessions = list(self._sessions)
        for session in sessions:
            session.close()

    def _send(
        self,
        method: str,
        url: str,
        body: Optional[UploadBody],
        headers: Dict[str, str],
        stream: bool,
    ) -> requests.Response:
        if not url.startswith(("http://", "https://")):
            raise FileStorageError("Signed URL must use HTTP(S)")
        try:
            response = self._session().request(
                method,
                url,
                data=body,
                headers=headers,
                timeout=self._timeout,
                stream=stream,
                # A signed URL answers directly. Following a redirect would send or
                # read the file at a host the Conductor server did not choose.
                allow_redirects=False,
            )
        except requests.RequestException:
            # Drop the original exception text: it can contain the signed URL.
            raise TransferError from None
        if not _HTTP_OK_MIN <= response.status_code < _HTTP_OK_MAX:
            response.close()
            raise TransferError(response.status_code)
        return response


class FileTransferAdapter(ABC):
    """Moves the bytes of one file to or from one storage backend."""

    #: Whether the backend accepts a file in parts. Only then does the client call
    #: ``upload_part``.
    supports_multipart = False

    @abstractmethod
    def upload(self, url: str, body: UploadBody) -> None:
        """Send *body* to the signed upload URL."""

    @abstractmethod
    def download(self, url: str, out: BinaryIO) -> None:
        """Stream the content at the signed download URL into *out*."""

    @abstractmethod
    def download_bytes(self, url: str) -> bytes:
        """Return the content at the signed download URL."""

    def upload_part(self, url: str, body: bytes, part_number: int) -> str:
        """Send one part (1-based *part_number*) to its signed URL and return the token
        that the server needs to complete the upload."""
        raise FileStorageError("This storage backend does not support multipart uploads")


class HttpFileTransferAdapter(FileTransferAdapter):
    """A plain signed-URL PUT and GET. Conductor-managed storage and GCS need no more."""

    def __init__(self, http: SignedUrlTransfer, upload_headers: Optional[Dict[str, str]] = None):
        self._http = http
        self._upload_headers = dict(upload_headers or {})

    def upload(self, url: str, body: UploadBody) -> None:
        self._http.put(url, body, self._upload_headers)

    def download(self, url: str, out: BinaryIO) -> None:
        self._http.get_to(url, out)

    def download_bytes(self, url: str) -> bytes:
        return self._http.get_bytes(url)


class S3TransferAdapter(HttpFileTransferAdapter):
    """S3 returns the ETag of each part, and completion needs every ETag."""

    STORAGE_TYPE = "S3"
    supports_multipart = True

    def upload_part(self, url: str, body: bytes, part_number: int) -> str:
        etag = self._http.put(url, body, {}).get("ETag")
        if not etag:
            raise FileStorageError("S3 part upload response did not include an ETag")
        return etag


class AzureBlobTransferAdapter(HttpFileTransferAdapter):
    """Azure Blob Storage rejects a single-request PUT without the blob type.

    A part is an Azure block. The server issues the blob URL; the client names the
    block, and completion commits the block IDs in order.
    """

    STORAGE_TYPE = "AZURE_BLOB"
    supports_multipart = True

    def __init__(self, http: SignedUrlTransfer):
        super().__init__(http, {"x-ms-blob-type": "BlockBlob"})

    def upload_part(self, url: str, body: bytes, part_number: int) -> str:
        # Same block IDs as the Java client. Azure needs IDs of equal length.
        block_id = base64.b64encode(f"block-{part_number:08d}".encode()).decode()
        separator = "&" if "?" in url else "?"
        block_url = f"{url}{separator}comp=block&blockid={quote(block_id, safe='')}"
        self._http.put(block_url, body, {})
        return block_id
