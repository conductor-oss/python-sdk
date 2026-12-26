"""Workers for the media transcoder example.

Each worker receives file handles (``conductor://file/<id>``) as plain strings,
moves the bytes it needs with ``FileClient``, and returns new handles. The
workflow only ever passes handle strings between tasks; the files themselves stay
in Conductor file storage.

The "transcode" and "thumbnail" steps write placeholder content so the example
runs anywhere without ffmpeg. Replace them with real media processing.
"""

import json
import tempfile
from functools import lru_cache
from pathlib import Path

from conductor.client.configuration.configuration import Configuration
from conductor.client.context import get_task_context
from conductor.client.file_client import FileClient, FileUploadOptions
from conductor.client.orkes_clients import OrkesClients
from conductor.client.worker.worker_task import worker_task


@lru_cache(maxsize=1)
def file_client() -> FileClient:
    """One client per worker process. A ``FileClient`` is safe to share across threads."""
    return OrkesClients(Configuration()).get_file_client()


@worker_task(task_definition_name="upload_primary_video", register_task_def=True)
def upload_primary_video() -> dict:
    """Upload content that exists only in memory, with an explicit name and type."""
    ctx = get_task_context()
    content = b"PRIMARY_VIDEO_DATA\n"  # stands in for bytes from a camera or an upload form
    handle = file_client().upload_bytes(
        ctx.get_workflow_instance_id(),
        content,
        FileUploadOptions(
            file_name="primary_video.mov",
            content_type="video/quicktime",
            task_id=ctx.get_task_id(),
        ),
    )
    print(f"[upload_primary_video] uploaded {handle}")
    return {"primary_video": handle}


@worker_task(task_definition_name="transcode_video", register_task_def=True)
def transcode_video(primary_video: str, resolution: str) -> dict:
    """Download a handle to a local file, process it, and upload the result from a path."""
    ctx = get_task_context()
    workflow_id = ctx.get_workflow_instance_id()
    files = file_client()
    with tempfile.TemporaryDirectory() as work:
        source = files.download(workflow_id, primary_video, Path(work) / "primary.mov")
        output = Path(work) / f"transcoded-{resolution}.mp4"
        output.write_bytes(f"TRANSCODED:{resolution}\n".encode() + source.read_bytes())
        # The file name comes from the path. A large file goes in parts automatically.
        handle = files.upload(
            workflow_id,
            output,
            FileUploadOptions(content_type="video/mp4", task_id=ctx.get_task_id()),
        )
    print(f"[transcode_video] uploaded {handle}")
    return {"output_file": handle}


@worker_task(task_definition_name="extract_thumbnail", register_task_def=True)
def extract_thumbnail(primary_video: str) -> dict:
    """Runs in a parallel branch next to transcode_video and reads the same handle."""
    ctx = get_task_context()
    workflow_id = ctx.get_workflow_instance_id()
    files = file_client()
    with tempfile.TemporaryDirectory() as work:
        files.download(workflow_id, primary_video, Path(work) / "primary.mov")
        thumbnail = Path(work) / "thumbnail.png"
        thumbnail.write_bytes(b"PNG_THUMBNAIL_DATA")
        handle = files.upload(
            workflow_id,
            thumbnail,
            FileUploadOptions(content_type="image/png", task_id=ctx.get_task_id()),
        )
    print(f"[extract_thumbnail] uploaded {handle}")
    return {"output_file": handle}


@worker_task(task_definition_name="create_manifest", register_task_def=True)
def create_manifest(transcoded_video: str, thumbnail: str) -> dict:
    """Read the metadata of two handles, then publish a JSON manifest."""
    ctx = get_task_context()
    workflow_id = ctx.get_workflow_instance_id()
    files = file_client()
    entries = {}
    for role, handle in (("video", transcoded_video), ("thumbnail", thumbnail)):
        meta = files.get_metadata(workflow_id, handle)
        print(f"[create_manifest] {role}: {meta.file_name} {meta.content_type} {meta.file_size} bytes")
        entries[role] = {
            "handle": handle,
            "fileName": meta.file_name,
            "contentType": meta.content_type,
            "size": meta.file_size,
        }
    manifest = json.dumps(entries, indent=2).encode()
    handle = files.upload_bytes(
        workflow_id,
        manifest,
        FileUploadOptions(
            file_name="manifest.json",
            content_type="application/json",
            task_id=ctx.get_task_id(),
        ),
    )
    print(f"[create_manifest] uploaded {handle}")
    return {"output_file": handle}
