"""OrkesFileClient against a real Conductor server.

The server needs file storage enabled (``conductor.file-storage.enabled=true``) and
the search endpoint ``GET /api/files/{workflowId}/search``. When it has neither, the
tests skip and say which one is missing.
"""

import uuid

import pytest

from conductor.client.file_client import FileStorageError, FileUploadOptions
from conductor.client.http.models.start_workflow_request import StartWorkflowRequest
from conductor.client.orkes_clients import OrkesClients
from conductor.client.workflow.conductor_workflow import ConductorWorkflow
from conductor.client.workflow.executor.workflow_executor import WorkflowExecutor
from conductor.client.workflow.task.wait_task import WaitTask
from tests.integration.conftest import cleanup_metadata

WORKFLOW_NAME = f"python_sdk_file_client_intg_{uuid.uuid4().hex[:8]}"
_MISSING = (404, 405)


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
    """A workflow that owns three files, or a skip when the server cannot store or search files."""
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
    try:
        files.search_files(workflow_id, size=1)
    except FileStorageError as e:
        if e.status in _MISSING:
            pytest.skip("Server has no GET /api/files/{workflowId}/search")
        raise
    return workflow_id, handles


def test_search_pages_through_the_workflows_files_oldest_first(files, owner):
    workflow_id, _ = owner

    page = files.search_files(workflow_id, start=1, size=1)

    assert page.total_hits == 3
    assert [f.file_name for f in page.results] == ["1.txt"]
    assert [f.file_name for f in files.iter_files(workflow_id, page_size=2)] == ["0.txt", "1.txt", "2.txt"]


def test_search_returns_only_the_workflows_own_files(files, owner, start_workflow):
    workflow_id, _ = owner
    other = start_workflow()
    files.upload_bytes(other, b"other", FileUploadOptions(file_name="other.txt"))

    assert [f.file_name for f in files.search_files(other).results] == ["other.txt"]
    assert "other.txt" not in [f.file_name for f in files.iter_files(workflow_id)]


def test_a_search_hit_downloads_and_matches_its_metadata(files, owner, tmp_path):
    workflow_id, handles = owner
    hit = files.search_files(workflow_id, size=1).results[0]

    target = files.download(workflow_id, hit.file_handle_id, tmp_path / "0.txt")

    assert hit.file_handle_id == handles[0]
    assert target.read_bytes() == b"content 0"
    assert files.download_bytes(workflow_id, hit.file_handle_id) == b"content 0"
    meta = files.get_metadata(workflow_id, hit.file_handle_id)
    assert meta.upload_status == "UPLOADED"
    assert meta.file_size == len(b"content 0")


def test_upload_from_a_path_round_trips_a_large_file(files, start_workflow, owner, tmp_path):
    workflow_id = start_workflow()
    source = tmp_path / "big.bin"
    source.write_bytes(bytes(range(256)) * 20_000)  # about 5 MB

    handle = files.upload(workflow_id, source)

    assert files.download(workflow_id, handle, tmp_path / "out.bin").read_bytes() == source.read_bytes()


def test_a_missing_file_fails_with_the_server_status(files, owner):
    workflow_id, _ = owner

    with pytest.raises(FileStorageError) as err:
        files.get_metadata(workflow_id, "conductor://file/does-not-exist")

    assert err.value.status == 404
