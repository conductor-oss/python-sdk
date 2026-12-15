"""Where the bytes of an upload come from: a local file or content in memory.

The client asks a source for its size, for the whole content in one request, or
for one part, and never checks which kind of source it has.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from conductor.client.file_client import FileStorageError
from conductor.client.orkes.file_transfer import FileTransferAdapter


class UploadSource(ABC):
    @abstractmethod
    def size(self) -> int:
        """The number of bytes to upload."""

    @abstractmethod
    def send(self, adapter: FileTransferAdapter, url: str) -> None:
        """Send the whole content to the signed upload URL in one request."""

    @abstractmethod
    def read_part(self, offset: int, length: int) -> bytes:
        """Return *length* bytes from *offset*."""


class BytesSource(UploadSource):
    def __init__(self, data: bytes):
        self._data = data

    def size(self) -> int:
        return len(self._data)

    def send(self, adapter: FileTransferAdapter, url: str) -> None:
        adapter.upload(url, self._data)

    def read_part(self, offset: int, length: int) -> bytes:
        return self._data[offset : offset + length]


class FileSource(UploadSource):
    """Streams from disk, so the whole file is never held in memory."""

    def __init__(self, path: Path):
        self._path = path

    def size(self) -> int:
        try:
            return self._path.stat().st_size
        except OSError as e:
            raise FileStorageError("Unable to read the upload source") from e

    def send(self, adapter: FileTransferAdapter, url: str) -> None:
        # Each attempt reopens the file, so a retry sends it from the start.
        try:
            with open(self._path, "rb") as f:
                adapter.upload(url, f)
        except OSError as e:
            raise FileStorageError("Unable to read the upload source") from e

    def read_part(self, offset: int, length: int) -> bytes:
        try:
            with open(self._path, "rb") as f:
                f.seek(offset)
                body = f.read(length)
        except OSError as e:
            raise FileStorageError("Unable to read the upload source") from e
        if len(body) != length:
            raise FileStorageError("Upload source changed while it was being uploaded")
        return body
