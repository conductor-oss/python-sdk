"""Tests for OrkesFileClient, the /api/files client.

Uses a real in-process HTTP server (no mocks, per repo test policy) that emulates
the file API with the Conductor-managed backend: file records, the raw content
endpoints the server hands out as upload and download URLs, and the
upload-complete transition.
"""

import base64
import dataclasses
import json
import re
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import requests

from conductor.client.configuration.configuration import Configuration
from conductor.client.file_client import (
    FileClient,
    FileMetadata,
    FileStorageError,
    FileUploadOptions,
)
from conductor.client.orkes import orkes_file_client, upload_source
from conductor.client.orkes.orkes_file_client import OrkesFileClient
from conductor.client.orkes.upload_source import FileSource
from conductor.client.orkes_clients import OrkesClients


class _FileServer:
    """In-memory state shared by the handler."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.records = {}
        self.content = {}
        self.next_id = 0
        self.requests = []
        # Failure knobs: number of times to fail, and with which status.
        self.fail_put = 0
        self.fail_put_status = 503
        self.fail_complete = 0
        self.fail_search = 0
        self.fail_get_midway = 0
        self.fail_record = 0
        self.stall_get = 0
        self.stall_seconds = 0.0
        self.empty_download_url = False
        self.redirect_content = False
        self.storage_type = "CONDUCTOR"
        self.base = ""
        # Multipart: parts by (file_id, part number or Azure block ID).
        self.parts = {}
        self.aborted = []
        self.completions = []
        self.fail_part = 0
        self.fail_part_status = 503
        self.part_without_etag = False
        self.fail_multipart_complete = 0


STATE = _FileServer()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _empty(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _record(self):
        STATE.requests.append((self.command, self.path, dict(self.headers)))

    def do_POST(self):
        self._record()
        if self.path == "/api/files":
            req = json.loads(self._body())
            STATE.next_id += 1
            file_id = f"f{STATE.next_id}"
            STATE.records[file_id] = {
                "fileHandleId": f"conductor://file/{file_id}",
                "fileName": req.get("fileName"),
                "contentType": req.get("contentType"),
                "workflowId": req["workflowId"],
                "taskId": req.get("taskId"),
                "storageType": STATE.storage_type,
                "uploadStatus": "UPLOADING",
            }
            return self._json(
                201,
                {
                    **STATE.records[file_id],
                    "uploadUrl": f"{STATE.base}/api/files/content/{req['workflowId']}/{file_id}",
                },
            )
        m = re.fullmatch(r"/api/files/([^/]+)/([^/]+)/multipart", self.path)
        if m:
            file_id = m.group(2)
            return self._json(
                200,
                {"fileHandleId": STATE.records[file_id]["fileHandleId"], "uploadId": f"up-{file_id}"},
            )
        m = re.fullmatch(r"/api/files/([^/]+)/([^/]+)/multipart/([^/]+)/complete", self.path)
        if m:
            file_id = m.group(2)
            tokens = json.loads(self._body())["partETags"]
            STATE.completions.append(tokens)
            rec = STATE.records[file_id]
            if rec["uploadStatus"] == "UPLOADED":
                # The upload is gone once completed, as on S3.
                return self._json(404, {"message": "no such upload"})
            if STATE.storage_type == "S3":
                # S3 numbers the ETags 1..N in list order.
                parts = [STATE.parts[(file_id, n)] for n in range(1, len(tokens) + 1)]
                if [etag for etag, _ in parts] != tokens:
                    return self._json(400, {"message": "bad etags"})
                content = b"".join(body for _, body in parts)
            else:
                content = b"".join(STATE.parts[(file_id, t)][1] for t in tokens)
            STATE.content[file_id] = content
            rec["uploadStatus"] = "UPLOADED"
            rec["fileSize"] = len(content)
            if STATE.fail_multipart_complete:
                STATE.fail_multipart_complete -= 1
                return self._json(503, {"message": "unavailable"})
            return self._json(
                200, {"fileHandleId": rec["fileHandleId"], "uploadStatus": "UPLOADED"}
            )
        m = re.fullmatch(r"/api/files/([^/]+)/([^/]+)/upload-complete", self.path)
        if m:
            wf, file_id = m.groups()
            rec = STATE.records.get(file_id)
            if rec is None or rec["workflowId"] != wf:
                return self._json(403, {"message": "forbidden"})
            if STATE.fail_complete:
                STATE.fail_complete -= 1
                # The server applied the change but the response was lost.
                rec["uploadStatus"] = "UPLOADED"
                return self._json(503, {"message": "unavailable"})
            if rec["uploadStatus"] == "UPLOADED":
                return self._json(409, {"message": "already uploaded"})
            rec["uploadStatus"] = "UPLOADED"
            rec["fileSize"] = len(STATE.content.get(file_id, b""))
            return self._json(
                200, {"fileHandleId": rec["fileHandleId"], "uploadStatus": "UPLOADED"}
            )
        return self._json(404, {"message": "not found"})

    def _redirect(self):
        self.send_response(307)
        self.send_header("Location", f"{STATE.base}/elsewhere")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_DELETE(self):
        self._record()
        m = re.fullmatch(r"/api/files/([^/]+)/([^/]+)/multipart/([^/]+)", self.path)
        if not m:
            return self._json(404, {})
        STATE.aborted.append(m.group(3))
        return self._empty(204)

    def _put_part(self):
        url = urlsplit(self.path)
        s3 = re.fullmatch(r"/s3/([^/]+)/(\d+)", url.path)
        azure = re.fullmatch(r"/azure/([^/]+)", url.path)
        if not s3 and not azure:
            return False
        body = self._body()
        if STATE.fail_part:
            STATE.fail_part -= 1
            self._empty(STATE.fail_part_status)
            return True
        if s3:
            file_id, number = s3.group(1), int(s3.group(2))
            etag = f'"etag-{number}"'
            STATE.parts[(file_id, number)] = (etag, body)
            self.send_response(200)
            if not STATE.part_without_etag:
                self.send_header("ETag", etag)
        else:
            q = parse_qs(url.query)
            if q.get("sig") != ["a+b/c="] or q.get("comp") != ["block"]:
                self._empty(403)
                return True
            STATE.parts[(azure.group(1), q["blockid"][0])] = (None, body)
            self.send_response(201)
        self.send_header("Content-Length", "0")
        self.end_headers()
        return True

    def do_PUT(self):
        self._record()
        if self._put_part():
            return
        m = re.fullmatch(r"/api/files/content/([^/]+)/([^/]+)", self.path)
        if not m:
            return self._json(404, {})
        if STATE.redirect_content:
            self._body()
            return self._redirect()
        body = self._body()
        if STATE.fail_put:
            STATE.fail_put -= 1
            return self._empty(STATE.fail_put_status)
        STATE.content[m.group(2)] = body
        return self._empty(204)

    def do_GET(self):
        self._record()
        url = urlsplit(self.path)
        m = re.fullmatch(r"/api/files/([^/]+)/search", url.path)
        if m:
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if STATE.fail_search:
                STATE.fail_search -= 1
                return self._json(503, {"message": "unavailable"})
            start, size = int(q.get("start", 0)), int(q.get("size", 100))
            files = [
                r
                for r in STATE.records.values()
                if r["workflowId"] == m.group(1) and r["uploadStatus"] == "UPLOADED"
            ]
            return self._json(
                200, {"totalHits": len(files), "results": files[start : start + size]}
            )
        m = re.fullmatch(r"/api/files/([^/]+)/([^/]+)/multipart/([^/]+)/part/(\d+)", self.path)
        if m:
            wf, file_id, _, number = m.groups()
            if STATE.storage_type == "S3":
                url = f"{STATE.base}/s3/{file_id}/{number}"
            else:
                # An Azure SAS URL names the blob, not the part, and is already signed.
                url = f"{STATE.base}/azure/{file_id}?sig=a%2Bb%2Fc%3D"
            return self._json(200, {"fileHandleId": f"conductor://file/{file_id}", "uploadUrl": url})
        m = re.fullmatch(r"/api/files/content/([^/]+)/([^/]+)", self.path)
        if m:
            if STATE.redirect_content:
                return self._redirect()
            if STATE.stall_get:
                STATE.stall_get -= 1
                time.sleep(STATE.stall_seconds)
            data = STATE.content.get(m.group(2))
            if data is None:
                return self._json(404, {})
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if STATE.fail_get_midway:
                # Promise the full length, send half, then drop the connection.
                STATE.fail_get_midway -= 1
                self.wfile.write(data[: len(data) // 2])
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(data)
            return
        m = re.fullmatch(r"/api/files/([^/]+)/([^/]+)(/[a-z-]+)?", self.path)
        if not m:
            return self._json(404, {})
        wf, file_id, suffix = m.groups()
        rec = STATE.records.get(file_id)
        if rec is None:
            return self._json(404, {"message": "not found"})
        if suffix is None:
            if STATE.fail_record:
                STATE.fail_record -= 1
                return self._json(503, {"message": "unavailable"})
            return self._json(200, rec)
        if suffix == "/upload-url":
            return self._json(
                200,
                {
                    "fileHandleId": rec["fileHandleId"],
                    "uploadUrl": f"{STATE.base}/api/files/content/{wf}/{file_id}",
                },
            )
        if suffix == "/download-url":
            if STATE.empty_download_url:
                return self._empty(200)
            if rec["uploadStatus"] != "UPLOADED":
                return self._json(400, {"message": "not uploaded"})
            return self._json(
                200,
                {
                    "fileHandleId": rec["fileHandleId"],
                    "downloadUrl": f"{STATE.base}/api/files/content/{wf}/{file_id}",
                },
            )
        return self._json(404, {})


@pytest.fixture(scope="module")
def server():
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    STATE.base = f"http://127.0.0.1:{httpd.server_port}"
    yield httpd
    httpd.shutdown()


@pytest.fixture
def client(server):
    _fresh_state(server)
    config = Configuration(server_api_url=f"{STATE.base}/api")
    return OrkesFileClient(config, retry_count=2, backoff_seconds=0)


def test_upload_and_download_bytes_round_trip(client):
    handle = client.upload_bytes(
        "wf-1", b"hello", FileUploadOptions(file_name="a.txt", content_type="text/plain")
    )

    assert handle == "conductor://file/f1"
    assert client.download_bytes("wf-1", handle) == b"hello"
    meta = client.get_metadata("wf-1", handle)
    assert meta.upload_status == "UPLOADED"
    assert meta.file_name == "a.txt"
    assert meta.content_type == "text/plain"
    assert meta.workflow_id == "wf-1"


def test_upload_path_uses_file_name_and_default_content_type(client, tmp_path):
    source = tmp_path / "report.md"
    source.write_text("# report")

    handle = client.upload("wf-1", source)

    meta = client.get_metadata("wf-1", handle)
    assert meta.file_name == "report.md"
    assert meta.content_type == "application/octet-stream"


def test_upload_records_task_id(client):
    handle = client.upload_bytes(
        "wf-1", b"x", FileUploadOptions(file_name="a.txt", task_id="task-9")
    )

    assert client.get_metadata("wf-1", handle).task_id == "task-9"


def test_download_to_path_replaces_destination(client, tmp_path):
    handle = client.upload_bytes("wf-1", b"new", FileUploadOptions(file_name="a.txt"))
    target = tmp_path / "out" / "a.txt"
    target.parent.mkdir()
    target.write_bytes(b"old")

    result = client.download("wf-1", handle, target)

    assert result == target
    assert target.read_bytes() == b"new"
    assert [p.name for p in target.parent.iterdir()] == ["a.txt"]


class _RecordingSession(requests.Session):
    def __init__(self):
        super().__init__()
        self.streamed = []
        self.put_bodies = []

    def request(self, method, url, **kwargs):
        self.streamed.append((method, kwargs.get("stream")))
        if method == "PUT":
            self.put_bodies.append(kwargs.get("data"))
        return super().request(method, url, **kwargs)


def _fresh_state(server):
    STATE.reset()
    STATE.base = f"http://127.0.0.1:{server.server_port}"


def _recording_client(server, retry_count=2):
    _fresh_state(server)
    session = _RecordingSession()
    config = Configuration(server_api_url=f"{STATE.base}/api")
    client = OrkesFileClient(
        config, retry_count=retry_count, backoff_seconds=0, session_factory=lambda: session
    )
    return client, session


def test_upload_path_streams_the_file(server, tmp_path):
    client, session = _recording_client(server)
    source = tmp_path / "big.bin"
    data = bytes(range(256)) * 12_000
    source.write_bytes(data)

    handle = client.upload("wf-1", source)

    assert not isinstance(session.put_bodies[0], bytes)
    assert client.download_bytes("wf-1", handle) == data


def test_upload_path_retry_sends_the_whole_file_again(server, tmp_path):
    client, _ = _recording_client(server)
    source = tmp_path / "a.txt"
    source.write_bytes(b"0123456789" * 100)
    STATE.fail_put = 1

    handle = client.upload("wf-1", source)

    assert client.download_bytes("wf-1", handle) == b"0123456789" * 100


def test_upload_of_an_empty_file_sends_content_length_zero(client, tmp_path):
    source = tmp_path / "empty.txt"
    source.write_bytes(b"")

    handle = client.upload("wf-1", source)

    put_headers = [h for (m, _, h) in STATE.requests if m == "PUT"][0]
    assert put_headers.get("Content-Length") == "0"
    assert "Transfer-Encoding" not in put_headers
    assert client.download_bytes("wf-1", handle) == b""


def test_download_to_path_streams_the_content(server, tmp_path):
    client, session = _recording_client(server)
    data = bytes(range(256)) * 12_000  # about 3 MB, more than one chunk
    handle = client.upload_bytes("wf-1", data, FileUploadOptions(file_name="big.bin"))

    target = client.download("wf-1", handle, tmp_path / "big.bin")

    assert target.read_bytes() == data
    assert ("GET", True) in session.streamed


def test_failed_download_keeps_destination_and_leaves_no_partial_file(client, tmp_path):
    handle = client.upload_bytes("wf-1", b"x", FileUploadOptions(file_name="a.txt"))
    STATE.records["f1"]["uploadStatus"] = "UPLOADING"  # download-url now returns 400
    target = tmp_path / "a.txt"
    target.write_bytes(b"old")

    with pytest.raises(FileStorageError) as err:
        client.download("wf-1", handle, target)

    assert err.value.status == 400
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["a.txt"]


def test_download_broken_midway_is_retried_from_the_start(client, tmp_path):
    data = b"0123456789" * 1000
    handle = client.upload_bytes("wf-1", data, FileUploadOptions(file_name="a.txt"))
    STATE.fail_get_midway = 1

    target = client.download("wf-1", handle, tmp_path / "a.txt")

    assert target.read_bytes() == data
    assert [p.name for p in tmp_path.iterdir()] == ["a.txt"]


def test_unwritable_download_destination_raises_file_storage_error(client, tmp_path):
    handle = client.upload_bytes("wf-1", b"x", FileUploadOptions(file_name="a.txt"))
    (tmp_path / "blocker").write_text("a file, not a folder")

    with pytest.raises(FileStorageError):
        client.download("wf-1", handle, tmp_path / "blocker" / "a.txt")


def test_unreadable_upload_source_raises_file_storage_error(client, tmp_path, monkeypatch):
    source = tmp_path / "a.txt"
    source.write_text("x")

    def gone(path, *args, **kwargs):
        raise FileNotFoundError(str(path))

    # The file passes the check in upload(), then disappears before it is opened.
    monkeypatch.setattr(upload_source, "open", gone, raising=False)

    with pytest.raises(FileStorageError):
        client.upload("wf-1", source)


def test_empty_download_url_response_raises_file_storage_error(client):
    handle = client.upload_bytes("wf-1", b"x", FileUploadOptions(file_name="a.txt"))
    STATE.empty_download_url = True

    with pytest.raises(FileStorageError):
        client.download_bytes("wf-1", handle)


def test_transfers_do_not_follow_redirects(client, tmp_path):
    handle = client.upload_bytes("wf-1", b"x", FileUploadOptions(file_name="a.txt"))
    STATE.redirect_content = True

    with pytest.raises(FileStorageError) as down:
        client.download("wf-1", handle, tmp_path / "a.txt")
    with pytest.raises(FileStorageError) as up:
        client.upload_bytes("wf-1", b"y", FileUploadOptions(file_name="b.txt"))

    assert down.value.status == 307 and up.value.status == 307
    assert not [p for (_, p, _) in STATE.requests if p == "/elsewhere"]


def test_file_client_is_a_contract_and_orkes_clients_builds_the_implementation():
    with pytest.raises(TypeError):
        FileClient()

    client = OrkesClients(Configuration(server_api_url="http://localhost/api")).get_file_client()

    assert isinstance(client, FileClient)
    assert isinstance(client, OrkesFileClient)


def test_each_thread_gets_its_own_transfer_session(server):
    _fresh_state(server)
    created = []
    errors = []

    def factory():
        session = requests.Session()
        created.append((threading.get_ident(), session))
        return session

    client = OrkesFileClient(
        Configuration(server_api_url=f"{STATE.base}/api"), retry_count=2, session_factory=factory
    )

    def work(name):
        try:
            client.upload_bytes("wf-1", b"x", FileUploadOptions(file_name=name))
            client.upload_bytes("wf-1", b"y", FileUploadOptions(file_name=name))
        except Exception as e:  # surfaced by the assertion below
            errors.append(e)

    threads = [threading.Thread(target=work, args=(f"{i}.txt",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(created) == 2
    assert len({ident for ident, _ in created}) == 2


def test_retries_and_failures_are_logged_with_ids_and_without_the_url(client, caplog):
    STATE.fail_put = 10

    with caplog.at_level("WARNING"):
        with pytest.raises(FileStorageError):
            client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    retries = [r for r in caplog.records if r.levelname == "WARNING"]
    failures = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(retries) == 2  # the last attempt has no retry to announce
    assert len(failures) == 1
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "workflow_id=wf-1" in text and "file_id=f1" in text
    assert "File upload failed" in failures[0].getMessage()
    assert "/api/files/content/" not in text


def test_a_missing_file_is_logged_as_a_warning_not_an_error(client, caplog):
    with caplog.at_level("WARNING"):
        with pytest.raises(FileStorageError):
            client.get_metadata("wf-1", "conductor://file/missing")

    assert [r.levelname for r in caplog.records] == ["WARNING"]


def test_download_of_a_missing_file_fails_as_a_download(client, tmp_path):
    with pytest.raises(FileStorageError) as err:
        client.download("wf-1", "conductor://file/missing", tmp_path / "out.bin")

    assert str(err.value) == "File download failed with HTTP 404"
    with pytest.raises(FileStorageError, match="File download failed"):
        client.download_bytes("wf-1", "conductor://file/missing")


def _impatient_client(retry_count, timeout):
    """A client whose only short timeout is the one under test: build it after setup."""
    return OrkesFileClient(
        Configuration(server_api_url=f"{STATE.base}/api"),
        retry_count=retry_count,
        timeout=timeout,
        backoff_seconds=0,
    )


def test_a_stalled_download_times_out_and_is_retried(client, tmp_path):
    handle = client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))
    impatient = _impatient_client(retry_count=2, timeout=0.2)
    STATE.stall_get, STATE.stall_seconds = 1, 0.5

    assert impatient.download("wf-1", handle, tmp_path / "a.txt").read_bytes() == b"data"


def test_a_download_that_always_stalls_fails_after_the_retries(client):
    handle = client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))
    impatient = _impatient_client(retry_count=1, timeout=0.1)
    STATE.stall_get, STATE.stall_seconds = 2, 0.3

    with pytest.raises(FileStorageError, match="File download failed after 2 attempts"):
        impatient.download_bytes("wf-1", handle)


def test_a_failed_completion_check_is_logged_and_retried(client, caplog):
    STATE.fail_complete, STATE.fail_record = 2, 1

    with caplog.at_level("WARNING"):
        handle = client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    assert client.get_metadata("wf-1", handle).upload_status == "UPLOADED"
    checks = [r for r in caplog.records if "Could not check" in r.getMessage()]
    assert [r.getMessage() for r in checks] == [
        "Could not check whether the upload completed, status 503; workflow_id=wf-1 file_id=f1"
    ]
    assert checks[0].exc_info is not None  # the swallowed error keeps its cause


def test_a_completion_answered_409_after_a_lost_response_is_a_success(client):
    # The first completion is applied but answered 503, and the check after it fails,
    # so the retried completion gets 409 from the server.
    STATE.fail_complete, STATE.fail_record = 1, 1

    handle = client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    assert client.get_metadata("wf-1", handle).upload_status == "UPLOADED"


@pytest.mark.parametrize("data", [5, "text", None])
def test_upload_bytes_rejects_data_that_is_not_bytes(client, data):
    with pytest.raises(FileStorageError, match="must be bytes"):
        client.upload_bytes("wf-1", data, FileUploadOptions(file_name="a.txt"))


def _recording_sessions(closed):
    """A session_factory whose sessions append themselves to *closed* when closed."""

    class _ClosingSession(requests.Session):
        def close(self):
            closed.append(self)
            super().close()

    return _ClosingSession


def test_close_closes_every_threads_session_and_the_client_stays_usable(server):
    _fresh_state(server)
    closed = []

    client = OrkesFileClient(
        Configuration(server_api_url=f"{STATE.base}/api"),
        session_factory=_recording_sessions(closed),
    )

    def upload():
        client.upload_bytes("wf-1", b"x", FileUploadOptions(file_name="a.txt"))

    uploaded, release = threading.Event(), threading.Event()

    def worker():  # stays alive until close(), so its session is still in use
        upload()
        uploaded.set()
        release.wait()

    thread = threading.Thread(target=worker)
    thread.start()
    uploaded.wait()
    upload()

    client.close()
    release.set()
    thread.join()

    assert len(closed) == 2
    upload()


def test_results_cannot_be_changed(client):
    handle = client.upload_bytes("wf-1", b"x", FileUploadOptions(file_name="a.txt"))
    metadata = client.get_metadata("wf-1", handle)

    with pytest.raises(dataclasses.FrozenInstanceError):
        metadata.file_name = "b.txt"


def test_a_with_block_closes_the_client(server):
    _fresh_state(server)
    closed = []

    config = Configuration(server_api_url=f"{STATE.base}/api")
    with OrkesFileClient(config, session_factory=_recording_sessions(closed)) as client:
        client.upload_bytes("wf-1", b"x", FileUploadOptions(file_name="a.txt"))
        assert closed == []

    assert len(closed) == 1


def test_an_adapter_can_be_plugged_in_for_a_storage_type(client):
    used = []

    class _RecordingAdapter(orkes_file_client.HttpFileTransferAdapter):
        def upload(self, url, body):
            used.append(url)
            super().upload(url, body)

    pluggable = OrkesFileClient(
        Configuration(server_api_url=f"{STATE.base}/api"), adapters={"conductor": _RecordingAdapter}
    )

    pluggable.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    assert len(used) == 1


@pytest.mark.parametrize("timeout", [0, -1])
def test_timeout_must_be_positive(timeout):
    with pytest.raises(FileStorageError):
        OrkesFileClient(Configuration(server_api_url="http://localhost/api"), timeout=timeout)


def test_metadata_without_a_handle_is_rejected():
    with pytest.raises(FileStorageError):
        FileMetadata.from_dict({"fileName": "a.txt"})


def test_server_errors_raise_file_storage_error_with_the_status(client):
    with pytest.raises(FileStorageError) as err:
        client.get_metadata("wf-1", "conductor://file/missing")

    assert err.value.status == 404
    assert "HTTP 404" in str(err.value)


def test_upload_retries_transient_put_failure_with_fresh_url(client):
    STATE.fail_put = 1

    handle = client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    assert client.download_bytes("wf-1", handle) == b"data"
    paths = [p for (m, p, _) in STATE.requests]
    assert "/api/files/wf-1/f1/upload-url" in paths


def test_upload_fails_fast_on_non_retryable_put_status(client):
    STATE.fail_put = 1
    STATE.fail_put_status = 400

    with pytest.raises(FileStorageError) as err:
        client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    assert "HTTP 400" in str(err.value)
    assert err.value.status == 400


def test_upload_gives_up_after_retry_count(client):
    STATE.fail_put = 10

    with pytest.raises(FileStorageError):
        client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    puts = [p for (m, p, _) in STATE.requests if m == "PUT"]
    assert len(puts) == 3


def _completion_posts():
    return [p for (m, p, _) in STATE.requests if m == "POST" and p.endswith("/upload-complete")]


def test_lost_completion_response_is_reconciled(client, caplog):
    STATE.fail_complete = 1

    with caplog.at_level("WARNING"):
        handle = client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    assert client.get_metadata("wf-1", handle).upload_status == "UPLOADED"
    assert len(_completion_posts()) == 1  # the check after the failure, not a 409, ends it
    reconciled = (
        "Upload completion failed with status 503, but the file is already uploaded; "
        "workflow_id=wf-1 file_id=f1"
    )
    assert [r.getMessage() for r in caplog.records] == [reconciled]
    assert caplog.records[0].exc_info is not None


def test_retries_wait_longer_each_time(server, caplog):
    _fresh_state(server)
    client = OrkesFileClient(
        Configuration(server_api_url=f"{STATE.base}/api"), retry_count=3, backoff_seconds=0.01
    )
    STATE.fail_put = 10

    with caplog.at_level("WARNING"), pytest.raises(FileStorageError):
        client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    waits = [re.search(r"retrying in (\S+)s", r.getMessage()) for r in caplog.records]
    assert [w.group(1) for w in waits if w] == ["0.01", "0.02", "0.04"]  # none after the last


def test_the_wait_doubles_up_to_five_seconds():
    assert [orkes_file_client._backoff_delay(0.2, n) for n in range(7)] == pytest.approx(
        [0.2, 0.4, 0.8, 1.6, 3.2, 5.0, 5.0]
    )


def test_backoff_must_not_be_negative():
    with pytest.raises(FileStorageError, match="backoff_seconds"):
        OrkesFileClient(Configuration(server_api_url="http://localhost/api"), backoff_seconds=-1)


def test_a_lost_response_on_the_last_completion_attempt_is_reconciled(client):
    # Every completion is applied but answered 503, and the checks fail until the last one.
    STATE.fail_complete, STATE.fail_record = 3, 2

    handle = client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    assert len(_completion_posts()) == 3
    assert client.get_metadata("wf-1", handle).upload_status == "UPLOADED"


def test_azure_upload_sends_block_blob_header(client):
    STATE.storage_type = "AZURE_BLOB"

    client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    put_headers = [h for (m, _, h) in STATE.requests if m == "PUT"][0]
    assert put_headers.get("x-ms-blob-type") == "BlockBlob"


def test_transfers_do_not_send_conductor_credentials(client):
    client.upload_bytes("wf-1", b"data", FileUploadOptions(file_name="a.txt"))

    put_headers = [h for (m, _, h) in STATE.requests if m == "PUT"][0]
    assert "X-Authorization" not in put_headers


@pytest.mark.parametrize("name", ["", ".", "..", "a/b.txt", "a\\b.txt", "a:b", "x" * 256])
def test_unsafe_file_names_are_rejected(client, name):
    with pytest.raises(FileStorageError):
        client.upload_bytes("wf-1", b"x", FileUploadOptions(file_name=name))
    assert STATE.requests == []


@pytest.mark.parametrize(
    "handle", [None, "", "f1", "s3://file/f1", "conductor://file/", "conductor://file/../x"]
)
def test_malformed_handles_are_rejected(client, handle):
    with pytest.raises(FileStorageError):
        client.download_bytes("wf-1", handle)
    assert STATE.requests == []


def test_workflow_id_is_required(client):
    with pytest.raises(FileStorageError):
        client.upload_bytes("", b"x", FileUploadOptions(file_name="a.txt"))


def test_upload_bytes_requires_file_name(client):
    with pytest.raises(FileStorageError):
        client.upload_bytes("wf-1", b"x", FileUploadOptions())


def test_download_destination_must_not_be_a_directory(client, tmp_path):
    handle = client.upload_bytes("wf-1", b"x", FileUploadOptions(file_name="a.txt"))

    with pytest.raises(FileStorageError):
        client.download("wf-1", handle, tmp_path)


def _upload_names(client, workflow_id, names):
    for name in names:
        client.upload_bytes(workflow_id, b"x", FileUploadOptions(file_name=name))


def test_search_files_returns_one_page_and_the_total(client):
    _upload_names(client, "wf-1", ["a.txt", "b.txt", "c.txt"])

    page = client.search_files("wf-1", start=1, size=1)

    assert page.total_hits == 3
    assert [f.file_name for f in page.results] == ["b.txt"]
    assert page.results[0].file_handle_id == "conductor://file/f2"
    assert ("GET", "/api/files/wf-1/search?start=1&size=1") in [
        (m, p) for (m, p, _) in STATE.requests
    ]


def test_search_files_returns_only_the_workflows_own_files(client):
    _upload_names(client, "parent", ["mine.txt"])
    _upload_names(client, "child", ["sub-workflow.txt"])

    assert [f.file_name for f in client.search_files("parent").results] == ["mine.txt"]


def test_search_files_of_a_workflow_with_no_files_is_empty(client):
    page = client.search_files("wf-1")

    assert page.total_hits == 0
    assert page.results == []


def test_search_files_retries_a_transient_server_error(client):
    _upload_names(client, "wf-1", ["a.txt"])
    STATE.fail_search = 1

    assert client.search_files("wf-1").total_hits == 1


def test_iter_files_walks_every_page(client):
    names = [f"{i}.txt" for i in range(5)]
    _upload_names(client, "wf-1", names)

    assert [f.file_name for f in client.iter_files("wf-1", page_size=2)] == names
    lists = [p for (m, p, _) in STATE.requests if p.startswith("/api/files/wf-1/search?")]
    assert len(lists) == 3


@pytest.mark.parametrize("start,size", [(-1, 10), (0, -1)])
def test_search_files_rejects_negative_paging(client, start, size):
    with pytest.raises(FileStorageError):
        client.search_files("wf-1", start=start, size=size)
    assert STATE.requests == []


def test_search_files_rejects_a_page_above_the_server_limit(client):
    with pytest.raises(FileStorageError):
        client.search_files("wf-1", size=5001)
    with pytest.raises(FileStorageError):
        client.iter_files("wf-1", page_size=5001)
    with pytest.raises(FileStorageError):
        client.iter_files("wf-1", page_size=0)
    assert STATE.requests == []


def test_search_files_with_size_zero_returns_only_the_total(client):
    _upload_names(client, "wf-1", ["a.txt", "b.txt"])

    page = client.search_files("wf-1", size=0)

    assert page.total_hits == 2
    assert page.results == []


def test_search_files_requires_workflow_id(client):
    with pytest.raises(FileStorageError):
        client.search_files("")


# ── multipart ────────────────────────────────────────────────────────────


_PART = 5 * 1024 * 1024
# Three parts: two full ones and a short last one.
_BIG = bytes(range(256)) * (2 * _PART // 256) + b"tail"


def _multipart_client(storage_type, retry_count=2, concurrency=1, **kwargs):
    """One part at a time unless *concurrency* says otherwise, so the order of the
    requests is fixed."""
    STATE.storage_type = storage_type
    config = Configuration(server_api_url=f"{STATE.base}/api")
    return OrkesFileClient(
        config,
        retry_count=retry_count,
        backoff_seconds=0,
        multipart_threshold=10,
        multipart_part_size=_PART,
        multipart_concurrency=concurrency,
        **kwargs,
    )


class _InFlightSession(requests.Session):
    """Counts the part uploads that are in flight at the same time. Each one waits a
    little before it is sent, so parts that run in parallel overlap."""

    lock = threading.Lock()
    in_flight = 0
    most = 0

    @classmethod
    def reset(cls):
        cls.in_flight = 0
        cls.most = 0

    def request(self, method, url, **kwargs):
        if method != "PUT" or not re.search(r"/(s3|azure)/", url):
            return super().request(method, url, **kwargs)
        cls = _InFlightSession
        with cls.lock:
            cls.in_flight += 1
            cls.most = max(cls.most, cls.in_flight)
        try:
            time.sleep(0.05)
            return super().request(method, url, **kwargs)
        finally:
            with cls.lock:
                cls.in_flight -= 1


def _source(tmp_path, data=_BIG):
    source = tmp_path / "big.bin"
    source.write_bytes(data)
    return source


def _part_url_requests():
    return [p for (m, p, _) in STATE.requests if m == "GET" and "/part/" in p]


def test_s3_upload_above_the_threshold_goes_in_parts(client, tmp_path):
    multipart = _multipart_client("S3")

    handle = multipart.upload("wf-1", _source(tmp_path))

    assert multipart.download_bytes("wf-1", handle) == _BIG
    assert STATE.completions == [[f'"etag-{n}"' for n in range(1, 4)]]
    assert "/api/files/content/wf-1/f1" not in [p for (m, p, _) in STATE.requests if m == "PUT"]
    assert _completion_posts() == []
    assert multipart.get_metadata("wf-1", handle).upload_status == "UPLOADED"


def test_azure_upload_above_the_threshold_commits_blocks_in_order(client, tmp_path):
    multipart = _multipart_client("AZURE_BLOB")

    handle = multipart.upload("wf-1", _source(tmp_path))

    assert multipart.download_bytes("wf-1", handle) == _BIG
    block_ids = STATE.completions[0]
    assert [base64.b64decode(b) for b in block_ids] == [
        f"block-{n:08d}".encode() for n in range(1, 4)
    ]
    part_puts = [h for (m, p, h) in STATE.requests if m == "PUT" and p.startswith("/azure/")]
    assert all("x-ms-blob-type" not in h for h in part_puts)


def test_a_file_at_the_threshold_is_one_request(client, tmp_path):
    multipart = _multipart_client("S3")

    handle = multipart.upload("wf-1", _source(tmp_path, b"0123456789"))

    assert multipart.download_bytes("wf-1", handle) == b"0123456789"
    assert STATE.completions == []
    assert len(_completion_posts()) == 1


def test_backends_without_multipart_are_one_request(client, tmp_path):
    conductor = _multipart_client("CONDUCTOR")
    conductor.upload("wf-1", _source(tmp_path))
    conductor.upload_bytes("wf-1", _BIG, FileUploadOptions(file_name="a.bin"))

    assert STATE.completions == []
    assert len(_completion_posts()) == 2


@pytest.mark.parametrize("storage_type", ["S3", "AZURE_BLOB"])
def test_bytes_above_the_threshold_go_in_parallel_parts(client, storage_type):
    _InFlightSession.reset()
    multipart = _multipart_client(storage_type, concurrency=3, session_factory=_InFlightSession)

    handle = multipart.upload_bytes("wf-1", _BIG, FileUploadOptions(file_name="a.bin"))

    assert _InFlightSession.most > 1
    assert len(STATE.completions) == 1 and len(STATE.completions[0]) == 3
    assert _completion_posts() == []
    assert multipart.download_bytes("wf-1", handle) == _BIG


def test_bytes_at_the_threshold_are_one_request(client):
    multipart = _multipart_client("S3")

    handle = multipart.upload_bytes("wf-1", b"0123456789", FileUploadOptions(file_name="a.bin"))

    assert multipart.download_bytes("wf-1", handle) == b"0123456789"
    assert STATE.completions == []
    assert len(_completion_posts()) == 1


def test_a_failed_part_is_retried_with_a_fresh_url(client, tmp_path):
    multipart = _multipart_client("S3")
    STATE.fail_part = 1

    handle = multipart.upload("wf-1", _source(tmp_path))

    assert multipart.download_bytes("wf-1", handle) == _BIG
    assert _part_url_requests().count("/api/files/wf-1/f1/multipart/up-f1/part/1") == 2
    assert STATE.aborted == []


def test_a_part_that_fails_for_good_aborts_the_upload(client, tmp_path, caplog):
    multipart = _multipart_client("S3")
    STATE.fail_part = 1
    STATE.fail_part_status = 400

    with caplog.at_level("WARNING"), pytest.raises(FileStorageError) as err:
        multipart.upload("wf-1", _source(tmp_path))

    assert err.value.status == 400
    assert STATE.aborted == ["up-f1"]
    assert STATE.completions == []
    assert "Aborting multipart upload after FileStorageError; workflow_id=wf-1 file_id=f1" in caplog.text


def test_a_part_without_an_etag_aborts_the_upload(client, tmp_path, caplog):
    multipart = _multipart_client("S3")
    STATE.part_without_etag = True

    with caplog.at_level("ERROR"), pytest.raises(FileStorageError, match="ETag"):
        multipart.upload("wf-1", _source(tmp_path))

    assert STATE.aborted == ["up-f1"]
    assert len(_part_url_requests()) == 1
    assert "workflow_id=wf-1 file_id=f1 part=1" in caplog.text


def test_a_lost_multipart_completion_response_is_reconciled(client, tmp_path):
    multipart = _multipart_client("S3")
    STATE.fail_multipart_complete = 1

    handle = multipart.upload("wf-1", _source(tmp_path))

    # The metadata check finds the file uploaded, so the completion is not sent again.
    assert len(STATE.completions) == 1
    assert STATE.aborted == []
    assert multipart.download_bytes("wf-1", handle) == _BIG


def test_too_many_parts_fail_before_the_upload_starts(client, tmp_path):
    multipart = _multipart_client("S3")
    source = tmp_path / "huge.bin"
    with open(source, "wb") as f:
        f.truncate(10_001 * _PART)  # sparse: takes no disk space

    with pytest.raises(FileStorageError, match="10000 parts; use a larger multipart_part_size"):
        multipart.upload("wf-1", source)

    assert not [p for (m, p, _) in STATE.requests if "/multipart" in p]


@pytest.mark.parametrize("storage_type", ["S3", "AZURE_BLOB"])
def test_parts_upload_in_parallel_and_complete_in_order(client, tmp_path, storage_type):
    _InFlightSession.reset()
    multipart = _multipart_client(storage_type, concurrency=3, session_factory=_InFlightSession)

    handle = multipart.upload("wf-1", _source(tmp_path))

    assert _InFlightSession.most > 1
    assert multipart.download_bytes("wf-1", handle) == _BIG
    expected = (
        [f'"etag-{n}"' for n in range(1, 4)]
        if storage_type == "S3"
        else [base64.b64encode(f"block-{n:08d}".encode()).decode() for n in range(1, 4)]
    )
    assert STATE.completions == [expected]


def test_no_more_parts_than_the_concurrency_are_in_flight(client, tmp_path):
    _InFlightSession.reset()
    multipart = _multipart_client("S3", concurrency=2, session_factory=_InFlightSession)

    multipart.upload("wf-1", _source(tmp_path))

    assert _InFlightSession.most == 2


def test_a_part_that_fails_in_parallel_cancels_the_rest_and_aborts_once(client, tmp_path):
    multipart = _multipart_client("S3", concurrency=2, session_factory=_InFlightSession)
    source = tmp_path / "ten.bin"
    with open(source, "wb") as f:
        f.truncate(10 * _PART)  # ten parts of zeros
    STATE.fail_part = 1
    STATE.fail_part_status = 400

    with pytest.raises(FileStorageError) as err:
        multipart.upload("wf-1", source)

    assert err.value.status == 400
    assert STATE.aborted == ["up-f1"]
    assert STATE.completions == []
    assert len(_part_url_requests()) < 10


class _InterruptingSession(requests.Session):
    """Sends SIGINT to the main thread, as Ctrl-C does, when the first part is sent."""

    def request(self, method, url, **kwargs):
        if method == "PUT" and "/s3/" in url and url.endswith("/1"):
            signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
            time.sleep(0.2)  # let the main thread take the interrupt first
        return super().request(method, url, **kwargs)


@pytest.mark.skipif(not hasattr(signal, "pthread_kill"), reason="needs POSIX signals")
def test_an_interrupted_upload_stops_new_parts_and_aborts(client, tmp_path, caplog):
    multipart = _multipart_client("S3", concurrency=2, session_factory=_InterruptingSession)
    source = tmp_path / "ten.bin"
    with open(source, "wb") as f:
        f.truncate(10 * _PART)  # ten parts of zeros

    with caplog.at_level("WARNING"), pytest.raises(KeyboardInterrupt):
        multipart.upload("wf-1", source)

    assert "Aborting multipart upload after KeyboardInterrupt; workflow_id=wf-1 file_id=f1" in caplog.text

    assert len(_part_url_requests()) < 10
    assert STATE.aborted == ["up-f1"]
    assert STATE.completions == []


def test_a_part_that_fails_for_good_is_named_in_the_log(client, tmp_path, caplog):
    multipart = _multipart_client("S3")
    STATE.fail_part = 1
    STATE.fail_part_status = 400

    with caplog.at_level("WARNING"), pytest.raises(FileStorageError, match="Multipart part 1 upload"):
        multipart.upload("wf-1", _source(tmp_path))

    assert "Multipart part 1 upload failed with HTTP 400; workflow_id=wf-1 file_id=f1" in caplog.text


def test_a_part_of_a_source_that_shrank_fails(tmp_path):
    source = _source(tmp_path)
    size = source.stat().st_size
    source.write_bytes(_BIG[:_PART])  # the last two parts are gone

    file = FileSource(source)
    assert file.read_part(0, _PART) == _BIG[:_PART]
    with pytest.raises(FileStorageError, match="changed while it was being uploaded"):
        file.read_part(_PART, min(_PART, size - _PART))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"multipart_threshold": -1},
        {"multipart_part_size": 5 * 1024 * 1024 - 1},
        {"multipart_concurrency": 0},
    ],
)
def test_multipart_settings_are_validated(kwargs):
    with pytest.raises(FileStorageError):
        OrkesFileClient(Configuration(server_api_url="http://localhost/api"), **kwargs)
