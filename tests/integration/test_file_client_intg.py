"""OrkesFileClient against a real Conductor server.

The server needs file storage enabled (``conductor.file-storage.enabled=true``);
without it every test skips. The search tests also need the endpoint
``GET /api/files/{workflowId}/search`` and skip without it.
"""

import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import pytest
import requests

from conductor.client.file_client import FileStorageError, FileUploadOptions
from conductor.client.http.models.start_workflow_request import StartWorkflowRequest
from conductor.client.orkes.orkes_file_client import OrkesFileClient
from conductor.client.orkes_clients import OrkesClients
from conductor.client.workflow.conductor_workflow import ConductorWorkflow
from conductor.client.workflow.executor.workflow_executor import WorkflowExecutor
from conductor.client.workflow.task.wait_task import WaitTask
from tests.integration.conftest import cleanup_metadata

WORKFLOW_NAME = f"python_sdk_file_client_intg_{uuid.uuid4().hex[:8]}"
_MISSING = (404, 405)
_PART = 5 * 1024 * 1024
_MULTIPART_STORAGE = ("S3", "AZURE_BLOB")


@pytest.fixture(scope="module")
def clients(conductor_config):
    return OrkesClients(conductor_config)


@pytest.fixture(scope="module")
def files(clients):
    return clients.get_file_client()


@pytest.fixture(scope="module")
def start_workflow(conductor_config, clients):
    """Start workflows that wait, so each one can own files; terminate them at the end."""
    workflow = ConductorWorkflow(
        executor=WorkflowExecutor(conductor_config), name=WORKFLOW_NAME, version=1
    )
    workflow.add(WaitTask(task_ref_name="wait"))
    workflow.register(overwrite=True)
    workflow_client = clients.get_workflow_client()
    started = []

    def start():
        workflow_id = workflow_client.start_workflow(
            StartWorkflowRequest(name=WORKFLOW_NAME, version=1)
        )
        started.append(workflow_id)
        return workflow_id

    yield start

    for workflow_id in started:
        try:
            workflow_client.terminate_workflow(workflow_id, reason="file client test done")
        except Exception:
            pass  # already finished; nothing to clean up
    cleanup_metadata(conductor_config, workflow_defs=[WORKFLOW_NAME])


@pytest.fixture(scope="module")
def owner(files, start_workflow):
    """A workflow that owns three files, or a skip when the server cannot store files."""
    workflow_id = start_workflow()
    try:
        handles = [
            files.upload_bytes(workflow_id, f"content {i}".encode(), FileUploadOptions(file_name=f"{i}.txt"))
            for i in range(3)
        ]
    except FileStorageError as e:
        if e.status in _MISSING:
            pytest.skip("Server has no file storage: set conductor.file-storage.enabled=true")
        raise
    return workflow_id, handles


@pytest.fixture(scope="module")
def searchable(files, owner):
    """The same workflow, or a skip when the server has no search endpoint.

    Search needs conductor-oss/conductor#1905; the other tests run without it."""
    workflow_id, _ = owner
    try:
        files.search_files(workflow_id, size=1)
    except FileStorageError as e:
        if e.status in _MISSING:
            pytest.skip("Server has no GET /api/files/{workflowId}/search")
        raise
    return owner


def test_search_pages_through_the_workflows_files_oldest_first(files, searchable):
    workflow_id, _ = searchable

    page = files.search_files(workflow_id, start=1, size=1)

    assert page.total_hits == 3
    assert [f.file_name for f in page.results] == ["1.txt"]
    assert [f.file_name for f in files.iter_files(workflow_id, page_size=2)] == ["0.txt", "1.txt", "2.txt"]


def test_search_returns_only_the_workflows_own_files(files, searchable, start_workflow):
    workflow_id, _ = searchable
    other = start_workflow()
    files.upload_bytes(other, b"other", FileUploadOptions(file_name="other.txt"))

    assert [f.file_name for f in files.search_files(other).results] == ["other.txt"]
    assert "other.txt" not in [f.file_name for f in files.iter_files(workflow_id)]


def test_a_search_hit_downloads_and_matches_its_metadata(files, searchable, tmp_path):
    workflow_id, handles = searchable
    hit = files.search_files(workflow_id, size=1).results[0]

    target = files.download(workflow_id, hit.file_handle_id, tmp_path / "0.txt")

    assert hit.file_handle_id == handles[0]
    assert target.read_bytes() == b"content 0"
    assert files.download_bytes(workflow_id, hit.file_handle_id) == b"content 0"
    meta = files.get_metadata(workflow_id, hit.file_handle_id)
    assert meta.upload_status == "UPLOADED"
    assert meta.file_size == len(b"content 0")


def test_upload_from_a_path_round_trips_in_one_request(files, start_workflow, owner, tmp_path):
    workflow_id = start_workflow()
    source = tmp_path / "big.bin"
    source.write_bytes(bytes(range(256)) * 20_000)  # about 5 MB, below the multipart threshold

    handle = files.upload(workflow_id, source)

    assert files.download(workflow_id, handle, tmp_path / "out.bin").read_bytes() == source.read_bytes()


class _CountingSession(requests.Session):
    """Counts PUTs. Parts upload from several threads, so the count takes a lock."""

    lock = threading.Lock()
    puts = 0

    def request(self, method, url, **kwargs):
        if method == "PUT":
            with _CountingSession.lock:
                _CountingSession.puts += 1
        return super().request(method, url, **kwargs)


@pytest.fixture
def in_parts(conductor_config, files, owner):
    """A client that sends every upload in parts of 5 MiB. Skips unless the server
    stores files on a backend that supports multipart."""
    workflow_id, handles = owner
    storage_type = files.get_metadata(workflow_id, handles[0]).storage_type
    if storage_type not in _MULTIPART_STORAGE:
        pytest.skip(f"Multipart needs S3 or Azure Blob storage; the server uses {storage_type}")
    _CountingSession.puts = 0
    return OrkesFileClient(
        conductor_config, multipart_threshold=0, multipart_part_size=_PART, session_factory=_CountingSession
    )


_THREE_PARTS = bytes(range(256)) * (2 * _PART // 256) + b"tail"


def test_upload_in_parts_round_trips_on_s3_and_azure(in_parts, files, start_workflow, tmp_path):
    source = tmp_path / "parts.bin"
    source.write_bytes(_THREE_PARTS)
    owner_id = start_workflow()

    handle = in_parts.upload(owner_id, source)

    assert _CountingSession.puts == 3
    assert files.download(owner_id, handle, tmp_path / "out.bin").read_bytes() == source.read_bytes()
    meta = files.get_metadata(owner_id, handle)
    assert meta.upload_status == "UPLOADED"
    assert meta.file_size == source.stat().st_size


def test_bytes_upload_in_parts_round_trips_on_s3_and_azure(in_parts, files, start_workflow):
    owner_id = start_workflow()

    handle = in_parts.upload_bytes(owner_id, _THREE_PARTS, FileUploadOptions(file_name="parts.bin"))

    assert _CountingSession.puts == 3
    assert files.download_bytes(owner_id, handle) == _THREE_PARTS
    assert files.get_metadata(owner_id, handle).file_size == len(_THREE_PARTS)


def test_a_missing_file_fails_with_the_server_status(files, owner):
    workflow_id, _ = owner

    with pytest.raises(FileStorageError) as err:
        files.get_metadata(workflow_id, "conductor://file/does-not-exist")

    assert err.value.status == 404


_EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "file_storage"


def _run_example(script: str) -> str:
    """Run an example in examples/file_storage against this server and return its output."""
    result = subprocess.run(
        [sys.executable, str(_EXAMPLES / script)],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_media_transcoder_example_runs(owner):
    assert '"fileName": "transcoded-720p.mp4"' in _run_example("media_transcoder.py")


def test_file_client_usage_example_runs(searchable):
    """This example calls search, so it needs the search endpoint too."""
    assert "all_file_names" in _run_example("file_client_usage.py")

