"""Media transcoder: pass files between workflow tasks as file handles.

    upload_primary_video
           |
         FORK ---------------------.
           |                       |
    transcode_video        extract_thumbnail
           |                       |
         JOIN ---------------------'
           |
    create_manifest

Each task hands the next one only a ``conductor://file/<id>`` string. The workers
are in ``media_workers.py``.

Needs a Conductor server with file storage enabled
(``conductor.file-storage.enabled=true``).

    export CONDUCTOR_SERVER_URL=http://localhost:8080/api
    python examples/file_storage/media_transcoder.py
"""

import sys

from conductor.client.automator.task_handler import TaskHandler
from conductor.client.configuration.configuration import Configuration
from conductor.client.workflow.conductor_workflow import ConductorWorkflow
from conductor.client.workflow.executor.workflow_executor import WorkflowExecutor
from conductor.client.workflow.task.fork_task import ForkTask

# Run as a script, so this file's folder is on sys.path and media_workers imports.
from media_workers import (
    create_manifest,
    extract_thumbnail,
    file_client,
    transcode_video,
    upload_primary_video,
)


def media_transcode_workflow(executor: WorkflowExecutor) -> ConductorWorkflow:
    upload = upload_primary_video(task_ref_name="upload_primary_video_ref")
    transcode = transcode_video(
        task_ref_name="transcode_ref",
        primary_video=upload.output("primary_video"),
        resolution="720p",
    )
    thumbnail = extract_thumbnail(
        task_ref_name="thumbnail_ref",
        primary_video=upload.output("primary_video"),
    )
    manifest = create_manifest(
        task_ref_name="manifest_ref",
        transcoded_video=transcode.output("output_file"),
        thumbnail=thumbnail.output("output_file"),
    )

    workflow = ConductorWorkflow(executor=executor, name="media_transcode", version=1)
    workflow >> upload >> ForkTask("fork_ref", [[transcode], [thumbnail]]) >> manifest
    workflow.output_parameters(
        {
            "primary_video": upload.output("primary_video"),
            "transcoded_video": transcode.output("output_file"),
            "thumbnail": thumbnail.output("output_file"),
            "manifest": manifest.output("output_file"),
        }
    )
    return workflow


def main() -> int:
    config = Configuration()
    executor = WorkflowExecutor(configuration=config)
    workflow = media_transcode_workflow(executor)
    workflow.register(overwrite=True)

    with TaskHandler(configuration=config, scan_for_annotated_workers=True) as task_handler:
        task_handler.start_processes()
        run = workflow.execute(workflow_input={}, wait_for_seconds=60)

    print(f"\nWorkflow {run.workflow_id}: {run.status}")
    for name, handle in (run.output or {}).items():
        print(f"  {name}: {handle}")
    if run.status != "COMPLETED":
        return 1

    manifest = file_client().download_bytes(run.workflow_id, run.output["manifest"])
    print(f"\nmanifest.json:\n{manifest.decode()}")
    print(f"See the execution at {config.ui_host}/execution/{run.workflow_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
