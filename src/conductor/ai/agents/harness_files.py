"""Run-scoped file storage behind the agent harness's file tools.

Every agent in a run sees one file tree, stored through Conductor's file API.
The server decides where the bytes go. Each write uploads a new immutable file
owned by the run's root execution, with the writing execution and the logical
path in the file name. A path resolves to its newest version, so the last
writer wins. A parent sees its sub-agents' files and a sub-agent sees its
parent's. Sibling sub-agents do not see each other's files. Needs
``conductor.file-storage.enabled=true`` and the
``GET /api/files/{workflowId}/search`` listing.

Paths: ``/a/b.md`` is run-global. A relative path resolves to the calling
agent's home directory: the root for the top-level agent, and
``subagents/<name>-<id>`` for a sub-agent. A sub-agent may write only inside
its home directory; it may read any path it can see.

Server: the file tools use the Configuration of the worker that runs them,
which is the runtime's own. :func:`list_run_files`, :func:`read_run_file` and
:func:`export_run` take a ``configuration``; without one they read it from the
environment.
"""

from __future__ import annotations

import logging
import os
import posixpath
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Tuple
from urllib.parse import quote, unquote

from conductor.ai.agents import harness_lineage
from conductor.ai.agents.harness_support import file_client, put, using
from conductor.ai.agents.tool import ToolContext

logger = logging.getLogger("conductor.ai.agents.harness_files")

# Separates the writer's execution id from the encoded path in a file name.
WRITER_SEPARATOR = "@"

# Files per list request. The server allows at most 5000.
LIST_PAGE_SIZE = 1000

# The file API's longest file name; the name holds the writer and the encoded path.
MAX_FILE_NAME = 255

# The content type of every file the agent harness uploads.
TEXT_CONTENT_TYPE = "text/plain; charset=utf-8"

# Each sub-agent's home directory lives under this run directory.
SUBAGENTS_DIR = "subagents"

# Characters of an execution id that name a sub-agent's directory and a file's writer.
SHORT_ID = 8


class PathError(ValueError):
    """A path the file tools refuse: outside the workspace, not the caller's to write, or too long."""


class _Version(NamedTuple):
    """The newest version one writer wrote of one path."""

    writer: str
    path: str
    item: Any


@dataclass
class FileEntry:
    """The newest version of one logical path."""

    path: str
    size: int
    owner: str = ""
    task_id: str = ""
    created_at: int = 0
    handle: Optional[str] = None


# ── paths ────────────────────────────────────────────────────────────────


def normalize(path: str) -> str:
    """Normalize a path to ``a/b.md`` form, refusing escapes from the run tree."""
    raw = (path or "").strip().lstrip("/")
    if not raw:
        return ""
    rel = posixpath.normpath(raw)
    if rel == ".":
        return ""
    if rel == ".." or rel.startswith("../"):
        raise PathError(f"path {path!r} is outside the workspace")
    return rel


def home_of(context: Optional[ToolContext]) -> str:
    """The calling agent's home directory: ``""`` for the top-level agent.

    A sub-agent runs as a sub-workflow, so an execution with a parent is a sub-agent.
    The agent harness itself must therefore run as a top-level execution: started
    as a sub-workflow, it would be treated as a sub-agent of its parent.

    An agent that a handoff started takes over the place of the agent it came
    from, so it gets that agent's home: the root after a handoff from the
    top-level agent, the sub-agent's directory after a handoff from a sub-agent.
    """
    if context is None or not context.execution_id:
        return ""
    seat = harness_lineage.seat_of(context.execution_id)
    if not harness_lineage.ancestors(seat):
        return ""
    if seat == context.execution_id:
        name = context.agent_name or "subagent"  # a task without a workflow name
    else:
        name = harness_lineage.name_of(seat) or "subagent"
    return f"{SUBAGENTS_DIR}/{name}-{seat[:SHORT_ID]}"


def resolve(context: Optional[ToolContext], path: str) -> str:
    """Resolve a tool path: absolute paths are run-global, relative ones start at home."""
    if (path or "").strip().startswith("/"):
        return normalize(path)
    return normalize(posixpath.join(home_of(context), (path or "").strip()))


def check_writable(context: Optional[ToolContext], path: str) -> None:
    """Refuse writes outside the caller's own area.

    A sub-agent writes only inside its home directory. Every other agent,
    including the top-level one, may write anywhere except another sub-agent's
    directory, so what a sub-agent produced stays as it wrote it.
    """
    home = home_of(context)
    if not path:
        raise PathError("path must name a file")
    if home:
        if path != home and not path.startswith(home + "/"):
            raise PathError(
                f"a sub-agent may only write inside its own directory /{home}; "
                f"use a relative path such as {posixpath.basename(path)!r}"
            )
    elif path == SUBAGENTS_DIR or path.startswith(SUBAGENTS_DIR + "/"):
        raise PathError(
            f"/{path} belongs to a sub-agent and only that sub-agent can change it; "
            "write your own file instead"
        )


# ── storage ──────────────────────────────────────────────────────────────


# Every file of a run is owned by the run's root execution. The file name holds
# the writing execution and the logical path, so one search of the root lists
# the run. Every write is a new version; the newest one wins. A worker keeps the
# versions it has seen and asks the server only for newer ones.

_listings_lock = threading.Lock()
_listings: Dict[str, "_Listing"] = {}  # root execution id -> what this worker has read


def _versions(context: Optional[ToolContext]) -> Tuple[_Version, ...]:
    """(writer, path, version) for the newest version each writer wrote of each path.

    Oldest first, in the server's order.
    """
    root = harness_lineage.root_of(_execution(context))
    with _listings_lock:
        listing = _listings.get(root)
        if listing is None:
            listing = _Listing()
            put(_listings, root, listing)
    # Held across the search request, so two calls do not read the same new
    # versions twice. Each file tool worker runs one thread, so nobody waits
    # on it; with CONDUCTOR_WORKER_ISOLATION=thread the file tools share it.
    with listing.lock:
        _refresh(root, listing)
        return listing.newest


def _refresh(root: str, listing: "_Listing") -> None:
    """Add the versions uploaded since the last call.

    The server orders versions by creation time. A version created early but
    confirmed late lands among the ones already read and moves them, so the
    read starts at the last version already seen; when that version is no
    longer in its place, the whole list is read again. One case escapes the
    check: a version confirmed late while later pages are being read shifts
    the pages under the reader, and that version is skipped. It takes more
    than LIST_PAGE_SIZE versions in a run and an upload at that moment.
    """
    if listing.seen:
        pages = _pages(root, listing.seen - 1)
        first = next(pages, [])
        if first and first[0].file_handle_id == listing.last:
            listing.add(first[1:])
            for page in pages:
                listing.add(page)
            listing.publish()
            return
        listing.reset()
    for page in _pages(root, 0):
        listing.add(page)
    listing.publish()


def _pages(root: str, start: int) -> Iterator[List[Any]]:
    """The versions from *start* on, one page at a time."""
    read = 0
    while True:
        page = file_client().search_files(root, start + read, LIST_PAGE_SIZE)
        if not page.results:
            return
        yield page.results
        read += len(page.results)
        if start + read >= page.total_hits:
            return


def read(context: Optional[ToolContext], entry: FileEntry) -> bytes:
    """The content of one version."""
    root = harness_lineage.root_of(_execution(context))
    return file_client().download_bytes(root, entry.handle)


def check_path(context: Optional[ToolContext], path: str) -> None:
    """Refuse a path the file API cannot store, before any network call."""
    if len(_file_name(_execution(context), path)) > MAX_FILE_NAME:
        raise PathError(f"path {path!r} is too long; use a shorter name")


def write(
    context: Optional[ToolContext], path: str, data: bytes, written: Optional[FileEntry]
) -> FileEntry:
    """Store *data* at *path*, unless this tool call already did.

    *written* is the second value of :func:`lookup`: a retried delivery
    returns that version instead of uploading another. Only one agent can
    write a path: a sub-agent writes inside its own directory and no other
    agent may, so a write never replaces another agent's file.
    """
    from conductor.client.file_client import FileUploadOptions

    if written is not None:
        return written
    execution = _execution(context)
    # The tools check first, before any request; this guards other callers.
    check_path(context, path)
    task_id = context.task_id if context else ""
    handle = file_client().upload_bytes(
        harness_lineage.root_of(execution),
        data,
        FileUploadOptions(
            file_name=_file_name(execution, path),
            content_type=TEXT_CONTENT_TYPE,
            task_id=task_id or None,
        ),
    )
    return FileEntry(path=path, size=len(data), owner=execution, task_id=task_id, handle=handle)


class _Listing:
    """What a worker knows of one run's versions.

    Only the newest version per writer and path is kept, so memory grows with
    the number of files, not with the number of writes.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.seen = 0  # versions read so far, in the server's order
        self.last: Optional[str] = None  # the id of the last one
        self._newest: Dict[Tuple[str, str], Any] = {}
        self._changed = False
        self.newest: Tuple[_Version, ...] = ()

    def add(self, items: List[Any]) -> None:
        if not items:
            return
        for item in items:
            writer, path = _split_name(item.file_name)
            if path:
                # Remove first, so the dict keeps the newest versions in the server's order.
                self._newest.pop((writer, path), None)
                self._newest[(writer, path)] = item
        self.seen += len(items)
        self.last = items[-1].file_handle_id
        self._changed = True

    def publish(self) -> None:
        """Build the snapshot readers get: once per refresh, and only when versions arrived."""
        if self._changed:
            self.newest = tuple(_Version(w, p, item) for (w, p), item in self._newest.items())
            self._changed = False


def _file_name(writer: str, path: str) -> str:
    """``<writer>@<path>``; the path is encoded, so it has no ``@`` or ``/``."""
    return f"{writer}{WRITER_SEPARATOR}{quote(path, safe='')}"


def _split_name(file_name: Optional[str]) -> Tuple[str, str]:
    """The writer and the logical path in a file name; empty for a file not written here.

    The file tools write only normalized paths. Any client with file API access
    to the run can choose a name, so a path such as ``../x`` or ``/etc/x`` is
    not one of them and is ignored. The writer is taken as named: a client that
    can upload to the run can write under any agent's name, so access to the
    run is the trust boundary.
    """
    writer, sep, encoded = (file_name or "").partition(WRITER_SEPARATOR)
    if not sep:
        return "", ""
    path = unquote(encoded)
    try:
        clean = normalize(path)
    except ValueError:
        return "", ""
    return (writer, path) if clean and clean == path else ("", "")


def _entry(path: str, writer: str, item: Any) -> FileEntry:
    return FileEntry(
        path=path,
        size=int(item.file_size or 0),
        owner=writer,
        task_id=item.task_id or "",
        created_at=int(item.created_at or 0),
        handle=item.file_handle_id,
    )


def _execution(context: Optional[ToolContext]) -> str:
    if context is None or not context.execution_id:
        raise ValueError("the agent harness file tools need a running execution")
    return context.execution_id


# ── what a caller sees ──────────────────────────────────────────────────


def _visible(caller: str, writer: str) -> bool:
    """A caller sees what it, an ancestor or a descendant wrote; siblings are not related.

    The first time a process meets a writer, this reads one workflow per level
    of its parent chain; harness_lineage caches the chain after that. A run has
    one writer per agent call, so the reads are bounded by the number of
    sub-agent calls, and each worker process pays them once.
    """
    if writer == caller or writer in harness_lineage.ancestors(caller):
        return True
    return caller in harness_lineage.ancestors_if_known(writer)


def _visible_versions(context: Optional[ToolContext]) -> Iterator[_Version]:
    """(writer, path, version) for each version the caller can see, oldest first."""
    caller = _execution(context)
    return (v for v in _versions(context) if _visible(caller, v.writer))


def list_files(context: Optional[ToolContext]) -> Dict[str, FileEntry]:
    """The newest version of every path the caller can see."""
    # Oldest first, so the newest version of each path wins.
    return {path: _entry(path, writer, item) for writer, path, item in _visible_versions(context)}


def lookup(
    context: Optional[ToolContext], path: str
) -> Tuple[Optional[FileEntry], Optional[FileEntry]]:
    """The newest version of *path* the caller can see, and the version this tool call already wrote.

    The second is set when this task, or the attempt it retries, already wrote
    *path*: a redelivery keeps the task id, a retry names the attempt before it
    in ``retried_task_id``. It is found only while that version is still the
    newest one its agent wrote of *path*.
    """
    caller = _execution(context)
    own_tasks = {t for t in (context.task_id, context.retried_task_id) if t} if context else set()
    current = written = None
    # Path first: checking visibility can read a writer's parent chain from the server.
    for writer, name, item in _versions(context):
        if name != path or not _visible(caller, writer):
            continue
        current = _entry(path, writer, item)  # oldest first, so the last match is newest
        if writer == caller and item.task_id in own_tasks:
            written = current
    return current, written


def text_of(data: bytes) -> Optional[str]:
    """*data* as text, or None when it is not UTF-8, such as a file another client uploaded."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


# ── helpers for code outside the agent ──────────────────────────────────


def list_run_files(execution_id: str, configuration: Any = None) -> Dict[str, FileEntry]:
    """Every file in a run, newest version per path. Pass the root execution id.

    Pass the runtime's *configuration* so the call goes to the same server;
    without one it is read from the environment.
    """
    with using(configuration):
        return list_files(ToolContext(execution_id=execution_id))


def read_run_file(execution_id: str, path: str, configuration: Any = None) -> str:
    """Read one file of a run as text. Pass the root execution id and the runtime's *configuration*."""
    context = ToolContext(execution_id=execution_id)
    with using(configuration):
        entry, _ = lookup(context, normalize(path))
        if entry is None:
            raise FileNotFoundError(path)
        text = text_of(read(context, entry))
    if text is None:
        raise ValueError(f"{path} is not a text file")
    return text


def export_files(
    context: Optional[ToolContext], dest: "os.PathLike[str] | str", prefix: str = ""
) -> List[str]:
    """Copy the newest version of every file the caller can see into *dest*.

    Paths keep their workspace layout under *dest*. Pass *prefix* (a workspace
    path such as ``"/src"``) to export one directory only. Returns the exported
    workspace paths. Used to inspect a run's files on disk.

    A path that would land outside *dest*, through a symlink already in
    *dest*, is skipped with a warning.
    """
    root = Path(dest).resolve()
    want = normalize(prefix)
    exported = []
    for path, entry in list_files(context).items():
        if want and path != want and not path.startswith(want + "/"):
            continue
        target = (root / path).resolve()
        try:
            target.relative_to(root)
        except ValueError:  # a symlink under root points outside it
            logger.warning(
                "Skipped file %r of execution %s: its path is outside %s",
                path,
                _execution(context),
                root,
            )
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(read(context, entry))
        exported.append(path)
    return exported


def export_run(
    execution_id: str,
    dest: "os.PathLike[str] | str",
    prefix: str = "",
    configuration: Any = None,
) -> List[str]:
    """Copy a run's files into *dest* for inspection.

    Pass the root execution id and the runtime's *configuration*.
    """
    with using(configuration):
        return export_files(ToolContext(execution_id=execution_id), dest, prefix)
