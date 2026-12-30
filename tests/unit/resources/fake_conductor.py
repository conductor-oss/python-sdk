"""An in-process fake Conductor server for agent harness unit tests.

A real HTTP server (no mocks, per repo test policy) that emulates the file API, the
workflow API and ``GET /api/tasks/{taskId}``. ``GET /api/files/{workflowId}/search`` returns a ``SearchResult``
of only the files that workflow owns. ``GET /api/workflow/{id}`` returns the
parent id, so the client can find a sub-agent's run, and 404 for an unknown id,
as the real server does. Downloads follow the server's family rule: a workflow may
read files owned by itself, its ancestors and its descendants.
"""

import json
import re
from collections import OrderedDict
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from conductor.ai.agents import harness_files, harness_handoff, harness_lineage, harness_support

# Top-level executions; every other known execution is a sub-workflow in PARENTS.
TOP_LEVEL = {"root", "exec-1", "exec-2", "front"}

# root has two sub-agent executions; they are siblings. sub-a has a sub-agent of its own.
# Handoffs: run "root" calls sub-agent "desk", which hands off to "refund", which calls
# sub-agent "policy", and later hands off to "closer". Top-level "front" hands off to "billing".
PARENTS = {
    "sub-a": "root", "sub-b": "root", "sub-a-1": "sub-a", "sub-1": "exec-1",
    "desk": "root", "refund": "desk", "policy": "refund", "billing": "front",
    "closer": "refund",
}

# Workflow names, and the parent's task that started each sub-workflow, for the
# executions the handoff tests use. The server names a handoff task
# <from>_transfer_<to> and a sub-agent call after the model's tool call id.
NAMES = {"root": "support_lead", "desk": "order_desk", "refund": "refund_specialist",
         "policy": "policy_checker", "front": "front_desk", "billing": "billing",
         "closer": "closer"}
STARTED_BY = {"desk": "t-desk", "refund": "t-refund", "policy": "t-policy", "billing": "t-billing",
              "closer": "t-closer"}
TASK_REFS = {"t-desk": "call_abc_0__1", "t-refund": "order_desk_transfer_refund_specialist",
             "t-policy": "call_def_0__1", "t-billing": "front_desk_transfer_billing",
             "t-closer": "refund_specialist_transfer_closer"}


def _llm(messages, output):
    return {"taskType": "LLM_CHAT_COMPLETE", "status": "COMPLETED",
            "inputData": {"messages": messages}, "outputData": output}


# The model calls of the agents in the handoff chain desk -> refund -> closer. Each
# agent's last call holds its whole conversation and ends with its handoff.
LLM_TASKS = {
    "desk": [
        _llm([{"role": "system", "message": "You handle orders."},
              {"role": "user", "message": "Order A-1001 arrived broken. Refund?"}],
             {"result": "", "toolCalls": [{"name": "lookup_order",
                                            "inputParameters": {"method": "lookup_order", "order_id": "A-1001"}}]}),
        _llm([{"role": "system", "message": "You handle orders."},
              {"role": "user", "message": "Order A-1001 arrived broken. Refund?"},
              {"role": "tool_call", "toolCalls": [{"name": "lookup_order",
                                                    "inputParameters": {"method": "lookup_order", "order_id": "A-1001"}}]},
              {"role": "tool", "message": '{"delivered": "2026-12-20"}', "toolCalls": [{"name": "lookup_order"}]}],
             {"result": [], "toolCalls": [{"name": "order_desk_transfer_to_refund_specialist",
                                            "inputParameters": {"method": "order_desk_transfer_to_refund_specialist"}}]}),
    ],
    "refund": [
        _llm([{"role": "system", "message": "You decide refunds."},
              {"role": "user", "message": 'Context:\n```json\n{\n  "todos": []\n}\n```\n\n'
                                          "Order A-1001 arrived broken. Refund?"},
              {"role": "tool_call", "toolCalls": [{"name": "harness_read_file",
                                                    "inputParameters": {"path": "handoff.md"}}]},
              {"role": "tool", "message": '{"content": "# Handoff: the conversation before you took over\\n..."}',
               "toolCalls": [{"name": "harness_read_file"}]},
              {"role": "assistant", "message": "Delivered 8 days ago: refundable."}],
             {"result": "", "toolCalls": [{"name": "refund_specialist_transfer_to_closer",
                                            "inputParameters": {}}]}),
    ],
}


def family(wf):
    """The server's rule: the workflow, every ancestor and every descendant, not siblings."""
    out = {wf}
    p = wf
    while p in PARENTS:
        p = PARENTS[p]
        out.add(p)
    children = [wf]
    while children:
        current = children.pop()
        for c, parent in PARENTS.items():
            if parent == current and c not in out:
                out.add(c)
                children.append(c)
    return out


class _State:
    def reset(self):
        self.records = {}
        self.content = {}
        self.clock = 0
        self.base = ""
        self.workflow_gets = 0
        self.workflow_gets_by_id = {}
        self.completed = set()
        self.searches_by_id = {}
        self.search_starts = []
        self.workflow_gets_with_tasks = 0
        self.task_gets = 0
        self.fail_status = None  # when set, every workflow read fails with it
        self.file_fail = {}  # "search" | "upload" | "download" -> the status that call fails with
        self.search_delay = 0.0  # seconds every search waits before it answers


STATE = _State()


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

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_POST(self):
        if self.path == "/api/files":
            if "upload" in STATE.file_fail:
                return self._json(STATE.file_fail["upload"], {"message": "failed"})
            req = json.loads(self._body())
            STATE.clock += 1
            file_id = f"f{STATE.clock}"
            STATE.records[file_id] = {
                "fileHandleId": f"conductor://file/{file_id}",
                "fileName": req.get("fileName"),
                "workflowId": req["workflowId"],
                "taskId": req.get("taskId"),
                "storageType": "CONDUCTOR",
                "uploadStatus": "UPLOADING",
                "createdAt": STATE.clock,
            }
            return self._json(201, {
                **STATE.records[file_id],
                "uploadUrl": f"{STATE.base}/api/files/content/{req['workflowId']}/{file_id}",
            })
        m = re.fullmatch(r"/api/files/([^/]+)/([^/]+)/upload-complete", self.path)
        if m:
            rec = STATE.records[m.group(2)]
            rec["uploadStatus"] = "UPLOADED"
            rec["fileSize"] = len(STATE.content.get(m.group(2), b""))
            return self._json(200, {"uploadStatus": "UPLOADED"})
        return self._json(404, {})

    def do_PUT(self):
        m = re.fullmatch(r"/api/files/content/([^/]+)/([^/]+)", self.path)
        STATE.content[m.group(2)] = self._body()
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        url = urlparse(self.path)
        m = re.fullmatch(r"/api/files/([^/]+)/search", url.path)
        if m:
            query = parse_qs(url.query)
            caller = m.group(1)
            time.sleep(STATE.search_delay)
            if "search" in STATE.file_fail:
                return self._json(STATE.file_fail["search"], {"message": "failed"})
            STATE.searches_by_id[caller] = STATE.searches_by_id.get(caller, 0) + 1
            start = int(query.get("start", ["0"])[0])
            STATE.search_starts.append(start)
            size = int(query.get("size", ["100"])[0])  # the server's default page
            items = [r for r in STATE.records.values()
                     if r["uploadStatus"] == "UPLOADED" and r["workflowId"] == caller]
            # The server's order: ORDER BY created_at, file_id.
            results = sorted(items, key=lambda r: (r["createdAt"], r["fileHandleId"]))
            return self._json(200, {"totalHits": len(results),
                                    "results": results[start:start + size]})
        m = re.fullmatch(r"/api/workflow/([^/]+)", url.path)
        if m:
            STATE.workflow_gets += 1
            wf = m.group(1)
            STATE.workflow_gets_by_id[wf] = STATE.workflow_gets_by_id.get(wf, 0) + 1
            if STATE.fail_status:
                return self._json(STATE.fail_status, {"message": "failed"})
            if wf not in TOP_LEVEL and wf not in PARENTS:
                return self._json(404, {"message": f"No such workflow found by id: {wf}"})
            if parse_qs(url.query).get("includeTasks") == ["true"]:
                STATE.workflow_gets_with_tasks += 1
            tasks = [{"taskType": "SUB_WORKFLOW", "subWorkflowId": c}
                     for c, parent in PARENTS.items() if parent == wf]
            tasks += LLM_TASKS.get(wf, [])
            return self._json(200, {"workflowId": wf,
                                    "workflowName": NAMES.get(wf),
                                    "parentWorkflowId": PARENTS.get(wf),
                                    "parentWorkflowTaskId": STARTED_BY.get(wf),
                                    "status": "COMPLETED" if wf in STATE.completed else "RUNNING",
                                    "tasks": tasks})
        m = re.fullmatch(r"/api/tasks/([^/]+)", url.path)
        if m:
            STATE.task_gets += 1
            if m.group(1) not in TASK_REFS:
                return self._json(404, {"message": "no such task"})
            return self._json(200, {"taskId": m.group(1), "referenceTaskName": TASK_REFS[m.group(1)]})
        m = re.fullmatch(r"/api/files/content/([^/]+)/([^/]+)", url.path)
        if m:
            if "download" in STATE.file_fail:
                return self._json(STATE.file_fail["download"], {"message": "failed"})
            data = STATE.content[m.group(2)]
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        m = re.fullmatch(r"/api/files/([^/]+)/([^/]+)", url.path)
        if m:
            caller, file_id = m.groups()
            if STATE.records[file_id]["workflowId"] not in family(caller):
                return self._json(403, {"message": "forbidden"})
            return self._json(200, STATE.records[file_id])
        m = re.fullmatch(r"/api/files/([^/]+)/([^/]+)/download-url", url.path)
        if m:
            caller, file_id = m.groups()
            if STATE.records[file_id]["workflowId"] not in family(caller):
                return self._json(403, {"message": "forbidden"})
            return self._json(200, {"downloadUrl":
                                    f"{STATE.base}/api/files/content/{caller}/{file_id}"})
        return self._json(404, {})


class _Server(HTTPServer):
    # One request at a time keeps the fake's state simple. The default backlog of 5
    # resets connections when many tool calls arrive at once; a real server queues them.
    request_queue_size = 128


@pytest.fixture(scope="module")
def server():
    httpd = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()


@pytest.fixture
def conductor(server, monkeypatch):
    """A clean fake server, with the client pointed at it and a fresh parent cache."""
    STATE.reset()
    STATE.base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("CONDUCTOR_SERVER_URL", f"{STATE.base}/api")
    monkeypatch.setattr(harness_lineage, "_lineage", harness_lineage._Lineage())
    monkeypatch.setattr(harness_handoff, "_conversations", OrderedDict())
    # No cached listing or environment Configuration leaks from the last test.
    monkeypatch.setattr(harness_files, "_listings", {})
    monkeypatch.setattr(harness_support, "_default", None)
    yield STATE
