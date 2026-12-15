"""Every public ``FileClient`` call, each in a small function you can copy.

Run it to see each call work against a server. It starts a workflow that waits,
so the workflow can own the files, and terminates it at the end.

Needs a Conductor server with file storage enabled
(``conductor.file-storage.enabled=true``).

    export CONDUCTOR_SERVER_URL=http://localhost:8080/api
    python examples/file_storage/file_client_usage.py
"""

import tempfile
from pathlib import Path
from typing import List, Optional

from conductor.client.configuration.configuration import Configuration
from conductor.client.file_client import FileClient, FileList, FileMetadata, FileUploadOptions
from conductor.client.http.models.start_workflow_request import StartWorkflowRequest
from conductor.client.orkes_clients import OrkesClients
from conductor.client.workflow.conductor_workflow import ConductorWorkflow
from conductor.client.workflow.executor.workflow_executor import WorkflowExecutor
from conductor.client.workflow.task.wait_task import WaitTask


def upload_path(files: FileClient, workflow_id: str, source: Path) -> str:
    """Upload a local file. The file name comes from the path."""
    return files.upload(workflow_id, source)


def upload_path_with_options(
    files: FileClient,
    workflow_id: str,
    source: Path,
    file_name: str,
    content_type: str,
    *,
    task_id: Optional[str] = None,
) -> str:
    """Upload a local file with an explicit name, type and owning task."""
    options = FileUploadOptions(file_name=file_name, content_type=content_type, task_id=task_id)
    return files.upload(workflow_id, source, options)


def upload_bytes(files: FileClient, workflow_id: str, data: bytes, file_name: str, content_type: str) -> str:
    """Upload content from memory. A file name is required."""
    return files.upload_bytes(workflow_id, data, FileUploadOptions(file_name=file_name, content_type=content_type))


def metadata(files: FileClient, workflow_id: str, file_handle_id: str) -> FileMetadata:
    """Read the name, type, size and upload status of a file."""
    return files.get_metadata(workflow_id, file_handle_id)


def download_to_path(files: FileClient, workflow_id: str, file_handle_id: str, destination: Path) -> Path:
    """Stream a file to disk. The destination is replaced only when the download is complete."""
    return files.download(workflow_id, file_handle_id, destination)


def download_bytes(files: FileClient, workflow_id: str, file_handle_id: str) -> bytes:
    """Read a small file into memory."""
    return files.download_bytes(workflow_id, file_handle_id)


def search_page(files: FileClient, workflow_id: str, start: int = 0, size: int = 20) -> FileList:
    """Read one page of the files that a workflow owns."""
    return files.search_files(workflow_id, start=start, size=size)


def all_file_names(files: FileClient, workflow_id: str) -> List[str]:
    """Walk every page of the files that a workflow owns."""
    return [meta.file_name for meta in files.iter_files(workflow_id, page_size=50)]


def _start_waiting_workflow(config: Configuration, clients: OrkesClients) -> str:
    workflow = ConductorWorkflow(executor=WorkflowExecutor(config), name="file_client_usage", version=1)
    workflow.add(WaitTask(task_ref_name="wait"))
    workflow.register(overwrite=True)
    return clients.get_workflow_client().start_workflow(StartWorkflowRequest(name="file_client_usage", version=1))


def main() -> None:
    config = Configuration()
    clients = OrkesClients(config)
    workflow_id = _start_waiting_workflow(config, clients)
    # The context manager closes the client's connections at the end.
    with clients.get_file_client() as files, tempfile.TemporaryDirectory() as work:
        report = Path(work) / "report.csv"
        report.write_text("region,total\neu,10\nus,12\n")

        csv_handle = upload_path(files, workflow_id, report)
        print(f"upload_path:              {csv_handle}")
        named = upload_path_with_options(files, workflow_id, report, "totals.csv", "text/csv")
        print(f"upload_path_with_options: {named}")
        note = upload_bytes(files, workflow_id, b"hello from memory", "note.txt", "text/plain")
        print(f"upload_bytes:             {note}")

        meta = metadata(files, workflow_id, named)
        print(f"metadata:                 {meta.file_name} {meta.content_type} {meta.file_size} bytes {meta.upload_status}")

        copy = download_to_path(files, workflow_id, csv_handle, Path(work) / "copy.csv")
        print(f"download_to_path:         {copy.read_text().splitlines()[0]} ...")
        print(f"download_bytes:           {download_bytes(files, workflow_id, note).decode()}")

        page = search_page(files, workflow_id)
        print(f"search_page:              {page.total_hits} files")
        print(f"all_file_names:           {sorted(all_file_names(files, workflow_id))}")

    clients.get_workflow_client().terminate_workflow(workflow_id, reason="file_client_usage done")


if __name__ == "__main__":
    main()
