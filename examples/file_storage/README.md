# File storage examples

These examples move files through a workflow as opaque `conductor://file/<id>` handle strings. A worker uploads a file with `FileClient` and returns the handle; the next task receives the handle as input and downloads the file. The file itself stays in Conductor file storage.

## Cases covered

| Case | Source |
|---|---|
| Upload content from memory with an explicit name and content type | `upload_primary_video` in [media_workers.py](media_workers.py) |
| Download a handle to a local file, process it, and upload the result from a path | `transcode_video` in [media_workers.py](media_workers.py) |
| Read the same handle from a parallel branch | `extract_thumbnail` in [media_workers.py](media_workers.py) |
| Read metadata, then publish a new file | `create_manifest` in [media_workers.py](media_workers.py) |
| Pass only handle strings between sequential and parallel tasks | [media_transcoder.py](media_transcoder.py) |
| Every public `FileClient` call in a small function | [file_client_usage.py](file_client_usage.py) |

A large upload uses the same calls. On S3 and Azure Blob Storage, `FileClient` sends a file larger than `multipart_threshold` (100 MiB) in parts, several at a time; other backends use one request.

## Worker pattern

Each worker follows the same steps:

1. Get the workflow ID from the task context. A file belongs to the workflow that uploaded it, and that workflow's family can read it.
2. Download the input handles it needs.
3. Upload what it produces, with `task_id` set to the current task.
4. Return the new handles as task output.

```python
@worker_task(task_definition_name="transcode_video", register_task_def=True)
def transcode_video(primary_video: str, resolution: str) -> dict:
    ctx = get_task_context()
    workflow_id = ctx.get_workflow_instance_id()
    files = file_client()
    with tempfile.TemporaryDirectory() as work:
        source = files.download(workflow_id, primary_video, Path(work) / "primary.mov")
        output = Path(work) / f"transcoded-{resolution}.mp4"
        output.write_bytes(transcode(source, resolution))
        handle = files.upload(
            workflow_id, output, FileUploadOptions(content_type="video/mp4", task_id=ctx.get_task_id())
        )
    return {"output_file": handle}
```

The transcode and thumbnail steps in this example write placeholder content, so the example runs without ffmpeg.

## Run

Start a Conductor server with file storage enabled, for example:

```properties
conductor.file-storage.enabled=true
conductor.file-storage.type=conductor
```

Then run either example:

```shell
export CONDUCTOR_SERVER_URL=http://localhost:8080/api
python examples/file_storage/media_transcoder.py
python examples/file_storage/file_client_usage.py
```

`media_transcoder.py` registers the `media_transcode` workflow, starts the four workers (they register their own task definitions), runs one execution, and prints the four handles and the manifest. `file_client_usage.py` starts a workflow that waits, runs each `FileClient` call, and terminates the workflow.
