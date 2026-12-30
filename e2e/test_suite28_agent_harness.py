"""Suite 28: agent harness — a sub-agent's file reaches the lead through the file API.

``agent_harness()`` gives an agent a plan, file tools and sub-agents. The files live
in a workspace that the agent and its sub-agents share, stored through the
Conductor file API.

Verifies:
- An agent harness with one sub-agent reaches COMPLETED.
- The sub-agent's file is in its own directory under ``/subagents/``.
- The lead reads that file and writes ``/report.md`` with its content, so a file
  written by one execution is read by another.
- ``list_run_files`` and ``read_run_file`` read the run's files from outside the agent.
- An agent a handoff starts takes over the place of the agent it came from: after
  a handoff from the top-level agent it writes at the root. This checks the
  server's name for the task that starts a handoff, which the harness reads.

Needs a server with file storage enabled (``conductor.file-storage.enabled=true``)
and the ``GET /api/files/{workflowId}/search`` listing; skipped otherwise.
"""

from __future__ import annotations

import os
import uuid

import pytest
import requests

from conductor.ai.agents import Agent, harness_files
from conductor.ai.agents.harness import agent_harness, list_run_files, read_run_file
from conductor.ai.agents.result import Status

pytestmark = [pytest.mark.e2e]

_API = os.environ.get("CONDUCTOR_SERVER_URL", "http://localhost:8080/api").rstrip("/")


def _file_storage_available() -> bool:
    try:
        r = requests.get(f"{_API}/files/{uuid.uuid4()}/search", timeout=3)
        return r.status_code == 200
    except Exception:
        return False


pytestmark.append(
    pytest.mark.skipif(
        not _file_storage_available(),
        reason=f"file storage search not available at {_API}/files/{{workflowId}}/search",
    )
)


class TestAgentHarnessFiles:
    def test_subagent_file_reaches_the_lead(self, runtime, model, monkeypatch):
        suffix = uuid.uuid4().hex[:8]
        # Not an English word: a model once copied KESTREL-... as KESTRAL-...
        code = f"QZX-{suffix.upper()}"
        note_taker = Agent(
            name=f"e2e_note_taker_{suffix}",
            model=model,
            instructions=(
                "Write the code word you are given to a file named note.md, with "
                "nothing else in it. Then reply with the full path harness_write_file returned."
            ),
        )
        lead = agent_harness(
            name=f"e2e_harness_lead_{suffix}",
            model=model,
            instructions=(
                f"Ask {note_taker.name} to write the code word {code} to its note file. "
                "Then read the file it wrote and write /report.md containing exactly "
                "the code word you read from that file. Then reply 'done'."
            ),
            subagents=[note_taker],
            max_turns=20,
        )

        result = runtime.run(lead, "Start.", timeout=600)

        assert result.status == Status.COMPLETED, (
            f"expected COMPLETED, got {result.status} (error={result.error})"
        )
        # One version per page, so the real server's listing order and paging are exercised.
        monkeypatch.setattr(harness_files, "LIST_PAGE_SIZE", 1)
        files = list_run_files(result.execution_id)
        notes = [p for p in files if p.startswith(f"subagents/{note_taker.name}-")]
        assert notes, f"no file in the sub-agent's directory: {sorted(files)}"
        assert any(code in read_run_file(result.execution_id, "/" + p) for p in notes)
        assert "report.md" in files, f"no /report.md: {sorted(files)}"
        assert code in read_run_file(result.execution_id, "/report.md")

    def test_a_handoff_takes_over_the_place(self, runtime, model):
        suffix = uuid.uuid4().hex[:8]
        code = f"QZX-{suffix.upper()}"
        closer = Agent(
            name=f"e2e_closer_{suffix}",
            model=model,
            instructions=(
                f"Write the code word {code} to a file named done.md, with nothing else "
                "in it. Then reply 'done'."
            ),
        )
        front = agent_harness(
            name=f"e2e_front_{suffix}",
            model=model,
            instructions=f"Do not write any file. Transfer the conversation to {closer.name} at once.",
            agents=[closer],
            max_turns=10,
        )

        result = runtime.run(front, "Start.", timeout=600)

        assert result.status == Status.COMPLETED, (
            f"expected COMPLETED, got {result.status} (error={result.error})"
        )
        files = list_run_files(result.execution_id)
        # At the root, not under /subagents/: the harness told the handoff apart from a sub-agent.
        assert "done.md" in files, f"no /done.md at the root: {sorted(files)}"
        assert files["done.md"].owner != result.execution_id, "done.md was written by the front agent"
        assert code in read_run_file(result.execution_id, "/done.md")
