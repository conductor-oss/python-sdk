"""Tests for the agent harness's file storage, against a fake server."""

import threading

import pytest

from conductor.ai.agents import harness_files, harness_lineage, harness_support
from conductor.ai.agents.harness import (
    edit_file,
    ls,
    read_file,
    write_file,
)
from conductor.ai.agents.tool import ToolContext
from tests.unit.resources.fake_conductor import conductor, server  # noqa: F401 (fixtures)


@pytest.fixture
def files(conductor):
    return conductor


def ctx(execution_id="root", agent_name="planner", task_id="t1"):
    return ToolContext(execution_id=execution_id, agent_name=agent_name, task_id=task_id)


def test_write_then_read_and_list(files):
    out = write_file.__wrapped__(path="notes/a.md", content="one\ntwo", context=ctx())
    assert out == {"path": "/notes/a.md", "bytes": 7}

    assert read_file.__wrapped__(path="/notes/a.md", context=ctx())["content"] == "one\ntwo"
    listing = ls.__wrapped__(path="notes", context=ctx())
    assert listing["entries"] == [
        {"name": "a.md", "type": "file", "size": 7, "written_by": "you"}
    ]
    # The run's root owns the file; the name holds the writer and the encoded path.
    record = next(iter(files.records.values()))
    assert record["workflowId"] == "root"
    assert record["fileName"] == "root@notes%2Fa.md"


def test_newest_version_wins_and_versions_are_kept(files):
    write_file.__wrapped__(path="r.md", content="v1", context=ctx(task_id="t1"))
    write_file.__wrapped__(path="r.md", content="v2", context=ctx(task_id="t2"))

    assert read_file.__wrapped__(path="r.md", context=ctx())["content"] == "v2"
    assert len(files.records) == 2


def test_newest_version_is_found_on_a_later_page(files, monkeypatch):
    monkeypatch.setattr(harness_files, "LIST_PAGE_SIZE", 2)
    for i in range(3):
        write_file.__wrapped__(path="r.md", content=f"v{i}", context=ctx(task_id=f"t{i}"))

    assert read_file.__wrapped__(path="r.md", context=ctx())["content"] == "v2"
    assert len(files.records) == 3
    # The worker keeps only the newest version of each path.
    assert len(harness_files._versions(ctx())) == 1


def test_retried_write_does_not_create_another_version(files):
    write_file.__wrapped__(path="r.md", content="v1", context=ctx(task_id="t1"))
    write_file.__wrapped__(path="r.md", content="v1", context=ctx(task_id="t1"))

    assert len(files.records) == 1


def test_retried_edit_is_not_applied_twice(files):
    write_file.__wrapped__(path="r.md", content="a b", context=ctx(task_id="t1"))
    first = edit_file.__wrapped__(
        path="r.md", old_string="a", new_string="z", context=ctx(task_id="t2")
    )
    again = edit_file.__wrapped__(
        path="r.md", old_string="a", new_string="z", context=ctx(task_id="t2")
    )

    assert first["replacements"] == 1
    assert again["note"] == "already applied"
    assert read_file.__wrapped__(path="r.md", context=ctx())["content"] == "z b"
    assert len(files.records) == 2


def test_parent_and_subagent_see_each_others_files(files):
    sub = ctx(execution_id="sub-a", agent_name="analyst", task_id="s1")
    out = write_file.__wrapped__(path="result.md", content="r", context=sub)
    assert out["path"] == "/subagents/analyst-sub-a/result.md"

    parent = ctx()
    got = read_file.__wrapped__(path=out["path"], context=parent)
    assert got["content"] == "r"
    assert ls.__wrapped__(path=out["path"].rsplit("/", 1)[0], context=parent)["entries"][0][
        "written_by"
    ] == "another agent (sub-a)"

    write_file.__wrapped__(path="/brief.md", content="b", context=parent)
    assert read_file.__wrapped__(path="/brief.md", context=sub)["content"] == "b"


def test_sibling_subagents_do_not_see_each_others_files(files):
    a = ctx(execution_id="sub-a", agent_name="analyst", task_id="s1")
    b = ctx(execution_id="sub-b", agent_name="analyst", task_id="s2")
    path = write_file.__wrapped__(path="result.md", content="r", context=a)["path"]

    assert read_file.__wrapped__(path=path, context=b)["error"] == "no such file"


def test_reading_one_file_reads_no_lineage_of_unrelated_writers(files, monkeypatch):
    write_file.__wrapped__(path="other.md", content="o", context=ctx(execution_id="sub-b", task_id="s2"))
    write_file.__wrapped__(path="/report.md", content="r", context=ctx())
    # A worker that has not met sub-b yet.
    monkeypatch.setattr(harness_lineage, "_lineage", harness_lineage._Lineage())
    files.workflow_gets_by_id = {}

    assert read_file.__wrapped__(path="/report.md", context=ctx(task_id="t2"))["content"] == "r"
    assert "sub-b" not in files.workflow_gets_by_id


def test_files_are_shared_along_the_whole_chain(files):
    grandchild = ctx(execution_id="sub-a-1", agent_name="analyst", task_id="g1")
    path = write_file.__wrapped__(path="deep.md", content="g", context=grandchild)["path"]
    write_file.__wrapped__(path="/brief.md", content="b", context=ctx())

    # Two levels apart, both ways.
    assert read_file.__wrapped__(path=path, context=ctx())["content"] == "g"
    assert read_file.__wrapped__(path="/brief.md", context=grandchild)["content"] == "b"
    # sub-b is the grandchild's parent's sibling, so not in its chain.
    uncle = ctx(execution_id="sub-b", agent_name="analyst", task_id="s2")
    assert read_file.__wrapped__(path=path, context=uncle)["error"] == "no such file"


def test_read_run_file_and_list_run_files(files):
    write_file.__wrapped__(path="report.md", content="final", context=ctx())

    assert harness_files.read_run_file("root", "/report.md") == "final"
    assert list(harness_files.list_run_files("root")) == ["report.md"]


def test_export_run_downloads_every_visible_file(files, tmp_path):
    write_file.__wrapped__(path="/src/m.py", content="x = 1", context=ctx())
    sub = ctx(execution_id="sub-a", agent_name="analyst", task_id="s1")
    tests = write_file.__wrapped__(path="test_m.py", content="t", context=sub)["path"]

    exported = harness_files.export_run("root", tmp_path)

    assert sorted(exported) == sorted(["src/m.py", tests.lstrip("/")])
    assert (tmp_path / "src" / "m.py").read_text() == "x = 1"


def test_file_tools_never_read_a_workflow_with_its_tasks(files):
    sub = ctx(execution_id="sub-a-1", agent_name="analyst", task_id="g1")
    write_file.__wrapped__(path="deep.md", content="g", context=sub)
    for i in range(3):
        write_file.__wrapped__(path=f"/r{i}.md", content="x", context=ctx(task_id=f"t{i}"))
        ls.__wrapped__(path="/", context=ctx())

    # A lead with many tasks would make every call slow; only parent ids are read.
    assert files.workflow_gets_with_tasks == 0
    # Each workflow is read once: a parent never changes.
    assert max(files.workflow_gets_by_id.values()) == 1


def test_only_new_versions_are_fetched(files):
    for i in range(3):
        write_file.__wrapped__(path=f"/r{i}.md", content="x", context=ctx(task_id=f"t{i}"))
    files.search_starts.clear()

    ls.__wrapped__(path="/", context=ctx())
    write_file.__wrapped__(path="/r3.md", content="x", context=ctx(task_id="t3"))
    ls.__wrapped__(path="/", context=ctx())

    # Every search starts at the last version the worker has seen, to check it is still
    # in place, and reads only what follows. A write lists before it uploads, so the
    # third write's own version is new to the next call.
    assert files.search_starts == [1, 2, 2]


def test_a_version_confirmed_late_is_still_listed(files):
    write_file.__wrapped__(path="/a.md", content="a", context=ctx(task_id="t1"))
    write_file.__wrapped__(path="/b.md", content="b", context=ctx(task_id="t2"))
    ls.__wrapped__(path="/", context=ctx())
    # Created before the others, confirmed after: it lands among the known versions.
    files.records["late"] = {
        "fileHandleId": "conductor://file/late",
        "fileName": "root@late.md",
        "workflowId": "root",
        "storageType": "CONDUCTOR",
        "uploadStatus": "UPLOADED",
        "fileSize": 1,
        "createdAt": 0,
    }
    files.content["late"] = b"l"

    names = [e["name"] for e in ls.__wrapped__(path="/", context=ctx())["entries"]]
    assert names == ["a.md", "b.md", "late.md"]


def test_a_path_too_long_for_a_file_name_is_refused(files):
    assert "too long" in write_file.__wrapped__(path="/" + "x" * 300, content="x", context=ctx())["error"]
    # Refused before any request to the server.
    assert files.search_starts == []


def test_a_binary_file_is_reported_not_decoded(files):
    files.records["bin"] = {
        "fileHandleId": "conductor://file/bin",
        "fileName": "root@image.png",
        "workflowId": "root",
        "storageType": "CONDUCTOR",
        "uploadStatus": "UPLOADED",
        "fileSize": 3,
        "createdAt": 1,
    }
    files.content["bin"] = b"\x89PN"

    got = read_file.__wrapped__(path="/image.png", context=ctx())
    assert got == {"path": "/image.png", "size": 3, "error": "not a text file"}
    edited = edit_file.__wrapped__(path="/image.png", old_string="P", new_string="Q", context=ctx())
    assert edited["error"] == "not a text file"


def test_concurrent_tool_calls_see_every_file(files, monkeypatch):
    # A one-entry cache is cleared on almost every call, while other threads use it.
    monkeypatch.setattr(harness_support, "CACHE_LIMIT", 1)
    errors = []

    def work(i):
        caller = ctx(task_id=f"t{i}") if i % 2 else ctx("sub-a", "analyst", f"s{i}")
        try:
            write_file.__wrapped__(path=f"f{i}.md", content=str(i), context=caller)
            ls.__wrapped__(path="/", context=caller)
        except Exception as e:  # collected and asserted below
            errors.append(e)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert len(files.records) == 16
    # The lead sees its own files and the sub-agent's.
    assert len(harness_files.list_run_files("root")) == 16


def test_a_file_name_not_written_here_does_not_break_the_tools(files):
    write_file.__wrapped__(path="a.md", content="a", context=ctx())
    # Another client uploaded to the run's root; the part before "@" is not an execution.
    files.records["foreign"] = {
        "fileHandleId": "conductor://file/foreign",
        "fileName": "export@2026.csv",
        "workflowId": "root",
        "storageType": "CONDUCTOR",
        "uploadStatus": "UPLOADED",
        "fileSize": 1,
        "createdAt": 99,
    }
    files.content["foreign"] = b"x"

    for _ in range(2):
        names = [e["name"] for e in ls.__wrapped__(path="/", context=ctx())["entries"]]
        assert names == ["a.md"]
    # The unknown id is looked up once, then remembered.
    assert files.workflow_gets_by_id["export"] == 1


def test_an_edit_lists_the_run_once(files):
    write_file.__wrapped__(path="r.md", content="a b", context=ctx(task_id="t1"))
    files.search_starts.clear()

    edit_file.__wrapped__(path="r.md", old_string="a", new_string="z", context=ctx(task_id="t2"))

    # One search finds both the current version and a retried delivery; the upload needs none.
    assert len(files.search_starts) == 1


def _upload_raw(files, key, file_name, created_at):
    """A file another client uploaded to the run's root under a name it chose."""
    files.records[key] = {
        "fileHandleId": f"conductor://file/{key}",
        "fileName": file_name,
        "workflowId": "root",
        "storageType": "CONDUCTOR",
        "uploadStatus": "UPLOADED",
        "fileSize": 1,
        "createdAt": created_at,
    }
    files.content[key] = b"x"


def test_a_file_name_with_a_path_outside_the_run_is_ignored(files, tmp_path):
    write_file.__wrapped__(path="notes.md", content="n", context=ctx())
    _upload_raw(files, "abs", "root@%2Fetc%2Fcron.d%2Fx", 98)
    _upload_raw(files, "up", "root@..%2F..%2F.bashrc", 99)
    out = tmp_path / "a" / "out"

    assert harness_files.export_run("root", out) == ["notes.md"]
    assert list(harness_files.list_run_files("root")) == ["notes.md"]
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == [
        "a",
        "a/out",
        "a/out/notes.md",
    ]


def test_export_skips_a_path_that_a_symlink_takes_outside_the_target(files, tmp_path):
    write_file.__wrapped__(path="link/x.md", content="x", context=ctx())
    write_file.__wrapped__(path="ok.md", content="o", context=ctx(task_id="t2"))
    out = tmp_path / "out"
    out.mkdir()
    (out / "link").symlink_to(tmp_path / "elsewhere", target_is_directory=True)

    assert harness_files.export_run("root", out) == ["ok.md"]
    assert not (tmp_path / "elsewhere").exists()


def test_a_search_that_times_out_raises_and_the_next_call_reads_again(files):
    import time

    import httpx
    from conductor.client.configuration.configuration import Configuration
    from conductor.client.file_client import FileStorageError

    write_file.__wrapped__(path="r.md", content="v1", context=ctx())
    config = Configuration(server_api_url=f"{files.base}/api")
    with httpx.Client(timeout=0.3) as http:
        config.http_connection = http
        files.search_delay = 1.0

        started = time.monotonic()
        with pytest.raises(FileStorageError, match="File search failed"):
            harness_files.list_run_files("root", configuration=config)
        # Fails within the client's timeout and retries, instead of hanging.
        assert time.monotonic() - started < 15

        files.search_delay = 0.0
        assert list(harness_files.list_run_files("root", configuration=config)) == ["r.md"]


def test_a_full_cache_drops_only_its_oldest_entry(monkeypatch):
    monkeypatch.setattr(harness_support, "CACHE_LIMIT", 2)
    cache = {}
    for key in ("a", "b", "c"):
        harness_support.put(cache, key, key)
    assert list(cache) == ["b", "c"]


def test_a_client_is_reused_per_configuration():
    from conductor.client.configuration.configuration import Configuration

    a, b = Configuration(server_api_url="http://a/api"), Configuration(server_api_url="http://a/api")
    with harness_support.using(a):
        first = harness_support.file_client()
        assert harness_support.file_client() is first
    with harness_support.using(b):
        assert harness_support.file_client() is not first


def _unreachable_env(monkeypatch):
    """Point the environment at a port nothing listens on, with fresh clients."""
    monkeypatch.setenv("CONDUCTOR_SERVER_URL", "http://127.0.0.1:9/api")
    monkeypatch.setattr(harness_files, "_listings", {})
    monkeypatch.setattr(harness_support, "_default", None)
    monkeypatch.setattr(harness_lineage, "_lineage", harness_lineage._Lineage())


def test_file_tools_use_the_configuration_of_the_worker(files, monkeypatch):
    from conductor.client.configuration.configuration import Configuration
    from conductor.client.context.task_context import _clear_task_context, _set_task_context
    from conductor.client.http.models import Task, TaskResult

    _unreachable_env(monkeypatch)
    config = Configuration(server_api_url=f"{files.base}/api")
    _set_task_context(Task(task_id="t1", workflow_instance_id="root"), TaskResult(), config)
    try:
        write_file.__wrapped__(path="r.md", content="v1", context=ctx())
        assert read_file.__wrapped__(path="r.md", context=ctx())["content"] == "v1"
    finally:
        _clear_task_context()
    assert len(files.records) == 1


def test_run_helpers_use_the_given_configuration(files, monkeypatch, tmp_path):
    from conductor.client.configuration.configuration import Configuration

    write_file.__wrapped__(path="r.md", content="v1", context=ctx())
    _unreachable_env(monkeypatch)
    config = Configuration(server_api_url=f"{files.base}/api")

    assert list(harness_files.list_run_files("root", configuration=config)) == ["r.md"]
    assert harness_files.read_run_file("root", "r.md", configuration=config) == "v1"
    assert harness_files.export_run("root", tmp_path, configuration=config) == ["r.md"]


def test_a_failed_search_raises_and_the_next_call_reads_again(files):
    from conductor.client.file_client import FileStorageError

    write_file.__wrapped__(path="r.md", content="v1", context=ctx())
    files.file_fail = {"search": 500}
    with pytest.raises(FileStorageError):
        read_file.__wrapped__(path="r.md", context=ctx(task_id="t2"))

    files.file_fail = {}
    assert read_file.__wrapped__(path="r.md", context=ctx(task_id="t3"))["content"] == "v1"


def test_a_failed_upload_raises_and_lists_no_version(files):
    from conductor.client.file_client import FileStorageError

    files.file_fail = {"upload": 500}
    with pytest.raises(FileStorageError):
        write_file.__wrapped__(path="r.md", content="v1", context=ctx())

    files.file_fail = {}
    assert ls.__wrapped__(path="/", context=ctx())["entries"] == []


def test_a_failed_download_raises(files):
    from conductor.client.file_client import FileStorageError

    write_file.__wrapped__(path="r.md", content="v1", context=ctx())
    files.file_fail = {"download": 500}
    with pytest.raises(FileStorageError):
        read_file.__wrapped__(path="r.md", context=ctx(task_id="t2"))


def test_read_run_file_refuses_a_binary_file(files):
    harness_files.write(ctx(), "b.bin", b"\xff\xfe\x00", None)

    with pytest.raises(ValueError, match="not a text file"):
        harness_files.read_run_file("root", "b.bin")


class _CountingServer:
    """A second fake server on its own port, sharing the fake's state, that counts its requests."""

    def __init__(self):
        from tests.unit.resources.fake_conductor import _Handler, _Server

        outer = self
        self.hits = 0

        class Counting(_Server):
            def finish_request(self, request, client_address):
                outer.hits += 1
                super().finish_request(request, client_address)

        self._httpd = Counting(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def configuration(self):
        from conductor.client.configuration.configuration import Configuration

        return Configuration(server_api_url=f"http://127.0.0.1:{self._httpd.server_port}/api")

    def close(self):
        self._httpd.shutdown()


def _meet_before_listing(monkeypatch, parties):
    """Make every caller of list_files wait until all have set their Configuration."""
    barrier = threading.Barrier(parties, timeout=10)
    real = harness_files.list_files

    def list_files(context):
        barrier.wait()
        return real(context)

    monkeypatch.setattr(harness_files, "list_files", list_files)


def _run_together(*targets):
    errors = []

    def guard(target):
        try:
            target()
        except BaseException as e:  # noqa: BLE001 - reported below
            errors.append(e)

    threads = [threading.Thread(target=guard, args=(t,)) for t in targets]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors, errors


def test_two_configurations_at_once_each_reach_their_own_server(files, monkeypatch):
    write_file.__wrapped__(path="r.md", content="v1", context=ctx())
    a, b = _CountingServer(), _CountingServer()
    try:
        config_a, config_b = a.configuration(), b.configuration()
        _meet_before_listing(monkeypatch, 2)
        rounds = 20

        def read_with(config):
            for _ in range(rounds):
                assert list(harness_files.list_run_files("root", configuration=config)) == ["r.md"]

        _run_together(lambda: read_with(config_a), lambda: read_with(config_b))
        # One search per call, each on the server its caller named.
        assert (a.hits, b.hits) == (rounds, rounds)
    finally:
        a.close()
        b.close()


def test_a_worker_thread_keeps_its_configuration_while_the_caller_uses_another(files, monkeypatch):
    from conductor.client.context.task_context import _clear_task_context, _set_task_context
    from conductor.client.http.models import Task, TaskResult

    write_file.__wrapped__(path="r.md", content="v1", context=ctx())
    worker, caller = _CountingServer(), _CountingServer()
    try:
        worker_config, caller_config = worker.configuration(), caller.configuration()
        _meet_before_listing(monkeypatch, 2)
        rounds = 20

        def tool_in_worker():
            _set_task_context(Task(task_id="t9", workflow_instance_id="root"), TaskResult(), worker_config)
            try:
                for _ in range(rounds):
                    assert [e["name"] for e in ls.__wrapped__(path="/", context=ctx())["entries"]] == ["r.md"]
            finally:
                _clear_task_context()

        def helper_in_caller():
            for _ in range(rounds):
                assert list(harness_files.list_run_files("root", configuration=caller_config)) == ["r.md"]

        _run_together(tool_in_worker, helper_in_caller)
        assert (worker.hits, caller.hits) == (rounds, rounds)
    finally:
        worker.close()
        caller.close()
