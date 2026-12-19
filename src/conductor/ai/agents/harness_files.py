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

import os
import posixpath
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple
from urllib.parse import quote, unquote

from conductor.ai.agents import harness_lineage
from conductor.ai.agents.harness_support import LazyClient, put, using
from conductor.ai.agents.tool import ToolContext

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
        raise ValueError(f"path {path!r} is outside the workspace")
    return rel


def home_of(context: Optional[ToolContext]) -> str:
    """The calling agent's home directory: ``""`` for the top-level agent.

    A sub-agent runs as a sub-workflow, so an execution with a parent is a sub-agent.
    The agent harness itself must therefore run as a top-level execution: started
    as a sub-workflow, it would be treated as a sub-agent of its parent.
    """
    if context is None or not context.execution_id:
        return ""
    if not harness_lineage.ancestors(context.execution_id):
        return ""
    return f"{SUBAGENTS_DIR}/{context.agent_name}-{context.execution_id[:8]}"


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
        raise ValueError("path must name a file")
    if home:
        if path != home and not path.startswith(home + "/"):
            raise ValueError(
                f"a sub-agent may only write inside its own directory /{home}; "
                f"use a relative path such as {posixpath.basename(path)!r}"
            )
    elif path == SUBAGENTS_DIR or path.startswith(SUBAGENTS_DIR + "/"):
        raise ValueError(
            f"/{path} belongs to a sub-agent and only that sub-agent can change it; "
            "write your own file instead"
        )


# ── backends ─────────────────────────────────────────────────────────────


class _Backend:
    def list(self, context: Optional[ToolContext]) -> Dict[str, FileEntry]:
        raise NotImplementedError

    def read(self, context: Optional[ToolContext], entry: FileEntry) -> bytes:
        raise NotImplementedError

    def write(
        self,
        context: Optional[ToolContext],
        path: str,
        data: bytes,
        written: Optional[FileEntry],
    ) -> FileEntry:
        """Store *data* at *path*, unless this tool call already did.

        *written* is the second value of :meth:`lookup`: a retried delivery
        returns that version instead of uploading another. Only one agent can
        write a path: a sub-agent writes inside its own directory and no other
        agent may, so a write never replaces another agent's file.
        """
        raise NotImplementedError

    def check_path(self, context: Optional[ToolContext], path: str) -> None:
        """Refuse a path this backend cannot store, before any network call."""

    def lookup(
        self, context: Optional[ToolContext], path: str
    ) -> Tuple[Optional[FileEntry], Optional[FileEntry]]:
        """The newest version of *path*, and the version this tool call already wrote.

        The second is set when the task is a retried delivery of a call that
        already wrote *path*. It is found only while that version is still the
        newest one its agent wrote of *path*.
        """
        return self.list(context).get(path), None


class ConductorBackend(_Backend):
    """Conductor's file API. Every write is a new version; the newest one wins.

    Every file of a run is owned by the run's root execution. The file name holds
    the writing execution and the logical path, so one search of the root lists
    the run. A worker keeps the versions it has seen and asks the server only for
    newer ones. A caller sees what it, its ancestors and its descendants wrote;
    sibling sub-agents do not see each other's files.
    """

    def __init__(self):
        self._client = LazyClient("get_file_client")
        self._lock = threading.Lock()
        self._listings: Dict[str, _Listing] = {}

    def _files(self):
        return self._client.get()

    def _execution(self, context: Optional[ToolContext]) -> str:
        if context is None or not context.execution_id:
            raise ValueError("the conductor file backend needs a running execution")
        return context.execution_id

    def _visible(self, caller: str, writer: str) -> bool:
        """A caller sees what it, an ancestor or a descendant wrote; siblings are not related."""
        if writer == caller or writer in harness_lineage.ancestors(caller):
            return True
        return caller in harness_lineage.ancestors_if_known(writer)

    # ── the run's versions ───────────────────────────────────────────────

    def versions(self, context: Optional[ToolContext]) -> Tuple[_Version, ...]:
        """(writer, path, version) for the newest version each writer wrote of each path.

        Oldest first, in the server's order.
        """
        root = harness_lineage.root_of(self._execution(context))
        with self._lock:
            listing = self._listings.get(root)
            if listing is None:
                listing = _Listing()
                put(self._listings, root, listing)
        with listing.lock:
            self._refresh(root, listing)
            return listing.newest

    def _refresh(self, root: str, listing: "_Listing") -> None:
        """Add the versions uploaded since the last call.

        The server orders versions by creation time. A version created early but
        confirmed late lands among the ones already read and moves them, so the
        read starts at the last version already seen; when that version is no
        longer in its place, the whole list is read again.
        """
        if listing.seen:
            items, _ = self._fetch(root, listing.seen - 1)
            if items and items[0].file_handle_id == listing.last:
                listing.add(items[1:])
                return
            listing.reset()
        items, _ = self._fetch(root, 0)
        listing.add(items)

    def _fetch(self, root: str, start: int) -> Tuple[List[Any], int]:
        """The versions from *start* on, and the server's total count."""
        items: List[Any] = []
        while True:
            page = self._files().search_files(root, start + len(items), LIST_PAGE_SIZE)
            items.extend(page.results)
            if not page.results or start + len(items) >= page.total_hits:
                return items, page.total_hits

    def _visible_versions(self, context: Optional[ToolContext]):
        """(writer, path, version) for each version the caller can see, oldest first."""
        caller = self._execution(context)
        return (v for v in self.versions(context) if self._visible(caller, v.writer))

    # ── the backend contract ─────────────────────────────────────────────

    def list(self, context):
        # Oldest first, so the newest version of each path wins.
        return {
            path: _entry(path, writer, item)
            for writer, path, item in self._visible_versions(context)
        }

    def read(self, context, entry):
        root = harness_lineage.root_of(self._execution(context))
        return self._files().download_bytes(root, entry.handle)

    def lookup(self, context, path):
        caller = self._execution(context)
        task_id = context.task_id if context else ""
        current = written = None
        for writer, name, item in self._visible_versions(context):
            if name != path:
                continue
            current = _entry(path, writer, item)  # oldest first, so the last match is newest
            if task_id and writer == caller and item.task_id == task_id:
                written = current
        return current, written

    def check_path(self, context, path):
        if len(_file_name(self._execution(context), path)) > MAX_FILE_NAME:
            raise ValueError(f"path {path!r} is too long; use a shorter name")

    def write(self, context, path, data, written):
        from conductor.client.file_client import FileUploadOptions

        if written is not None:
            return written
        execution = self._execution(context)
        # The tools check first, before any request; this guards other callers.
        self.check_path(context, path)
        task_id = context.task_id if context else ""
        handle = self._files().upload_bytes(
            harness_lineage.root_of(execution),
            data,
            FileUploadOptions(
                file_name=_file_name(execution, path),
                content_type=TEXT_CONTENT_TYPE,
                task_id=task_id or None,
            ),
        )
        return FileEntry(
            path=path, size=len(data), owner=execution, task_id=task_id, handle=handle
        )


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
        self.newest = tuple(_Version(w, p, item) for (w, p), item in self._newest.items())


def _file_name(writer: str, path: str) -> str:
    """``<writer>@<path>``; the path is encoded, so it has no ``@`` or ``/``."""
    return f"{writer}{WRITER_SEPARATOR}{quote(path, safe='')}"


def _split_name(file_name: Optional[str]) -> Tuple[str, str]:
    """The writer and the logical path in a file name; empty for a file not written here.

    The file tools write only normalized paths. Any client with file API access
    to the run can choose a name, so a path such as ``../x`` or ``/etc/x`` is
    not one of them and is ignored.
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


_conductor_backend = ConductorBackend()


def backend() -> _Backend:
    return _conductor_backend


# ── helpers for code outside the agent ──────────────────────────────────


def list_run_files(execution_id: str, configuration: Any = None) -> Dict[str, FileEntry]:
    """Every file in a run, newest version per path. Pass the root execution id.

    Pass the runtime's *configuration* so the call goes to the same server;
    without one it is read from the environment.
    """
    with using(configuration):
        return backend().list(ToolContext(execution_id=execution_id))


def read_run_file(execution_id: str, path: str, configuration: Any = None) -> str:
    """Read one file of a run as text. Pass the root execution id and the runtime's *configuration*."""
    context = ToolContext(execution_id=execution_id)
    with using(configuration):
        entry, _ = backend().lookup(context, normalize(path))
        if entry is None:
            raise FileNotFoundError(path)
        return backend().read(context, entry).decode("utf-8")


def export_files(
    context: Optional[ToolContext], dest: "os.PathLike[str] | str", prefix: str = ""
) -> List[str]:
    """Copy the newest version of every file the caller can see into *dest*.

    Paths keep their workspace layout under *dest*. Pass *prefix* (a workspace
    path such as ``"/src"``) to export one directory only. Returns the exported
    workspace paths. Used to inspect a run's files on disk.
    """
    root = Path(dest)
    want = normalize(prefix)
    store = backend()
    exported = []
    for path, entry in store.list(context).items():
        if want and path != want and not path.startswith(want + "/"):
            continue
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(store.read(context, entry))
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
