"""Pattern 3: Dual-Plane Memory & Nightly "Dream" Consolidation Workflow-as-Code.

Separates immutable **episodic memory** (Conductor's execution history) from curated
**semantic memory** (governed vector index), connected by an offline sleep-time
consolidation workflow scheduled nightly (e.g. ``0 30 3 * * ?``).

Highlights:
  - Parallel ``FORK_JOIN`` + ``JOIN`` expressed cleanly via Python list syntax:
    ``dream_wf >> episodes >> [episodes_json, [existing_mem, existing_json]] >> consolidate >> index_mem``
  - Server-side ``JsonJQTask`` serialization before prompt interpolation
  - Identical embedding provider/model pinned across ``LlmSearchIndex`` and
    ``LlmIndexText`` so query-time and index-time vector spaces never drift

Usage::

    python -m examples.agents.persistent_agent.dream_consolidation print-def
    python -m examples.agents.persistent_agent.dream_consolidation register
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List

from conductor.client.configuration.configuration import Configuration
from conductor.client.orkes_clients import OrkesClients
from conductor.client.worker.worker_task import worker_task
from conductor.client.workflow.conductor_workflow import ConductorWorkflow
from conductor.client.workflow.executor.workflow_executor import WorkflowExecutor
from conductor.client.workflow.task.json_jq_task import JsonJQTask
from conductor.client.workflow.task.llm_tasks.chat_message import ChatMessage, Role
from conductor.client.workflow.task.llm_tasks.llm_chat_complete import LlmChatComplete
from conductor.client.workflow.task.llm_tasks.llm_index_text import LlmIndexText
from conductor.client.workflow.task.llm_tasks.llm_search_index import LlmSearchIndex
from conductor.client.workflow.task.llm_tasks.utils.embedding_model import EmbeddingModel
from conductor.client.workflow.task.timeout_policy import TimeoutPolicy


@worker_task(task_definition_name="fetch_daily_agent_episodes")
def fetch_daily_agent_episodes(agent_name: str, since_epoch_ms: int) -> Dict[str, Any]:
    """Query completed agent runs and operator approval/rejection feedback since ``since_epoch_ms``."""
    agent_client = OrkesClients().get_agent_client()
    listing = agent_client.list_executions({"agentName": agent_name, "limit": 50})
    items: List[Dict[str, Any]] = (
        listing.get("results")
        or listing.get("executions")
        or (listing if isinstance(listing, list) else [])
    )

    summaries: List[Dict[str, Any]] = []
    themes: List[str] = []

    for item in items:
        start_time = int(item.get("startTime") or item.get("createTime") or 0)
        if since_epoch_ms and start_time and start_time < since_epoch_ms:
            continue
        exec_id = item.get("executionId") or item.get("workflowId")
        if not exec_id:
            continue
        detail = agent_client.get_execution(exec_id)
        output = detail.get("output") or {}
        summaries.append(
            {
                "execution_id": exec_id,
                "status": detail.get("status", item.get("status")),
                "finish_reason": output.get("finishReason"),
                "result": output.get("result"),
                "rejection_reason": output.get("rejectionReason"),
            }
        )
        if output.get("rejectionReason"):
            themes.append(str(output["rejectionReason"]))

    top_themes_query = (
        "; ".join(themes[:5])
        if themes
        else f"{agent_name} false positives, asset routing, and remediation lessons"
    )
    return {
        "count": len(summaries),
        "top_themes_query": top_themes_query,
        "summaries": summaries,
    }


def build_dream_consolidation_workflow(
    executor: WorkflowExecutor,
    *,
    agent_name: str = "secops_steward",
    vector_db: str = "pgvector-prod",
    namespace: str = "secops_memory",
    index: str = "incident_learnings",
    embedding_provider: str = "openai-prod",
    embedding_model: str = "text-embedding-3-small",
    consolidator_provider: str = "anthropic-prod",
    consolidator_model: str = "claude-sonnet-4-6",
    prompt_template: str = "secops_memory_consolidator_v1",
) -> ConductorWorkflow:
    """Build the nightly sleep-time memory consolidation workflow."""
    dream_wf = (
        ConductorWorkflow(
            name="secops_nightly_dream_consolidation",
            version=1,
            description="Sleep-time memory consolidation: distills daily episodes into semantic memory",
            executor=executor,
        )
        .timeout_seconds(1800)
        .timeout_policy(TimeoutPolicy.TIME_OUT_WORKFLOW)
    )

    episodes = fetch_daily_agent_episodes(
        task_ref_name="episodes_ref",
        agent_name=agent_name,
        since_epoch_ms=dream_wf.input("window_start_ms"),
    )

    # Branch A: serialize structured episodic summaries via server-side JQ
    episodes_json = JsonJQTask(
        task_ref_name="episodes_json_ref",
        script=".episodes | tojson",
    ).input_parameter("episodes", episodes.output("summaries"))

    # Branch B: retrieve existing semantic memories and serialize in parallel
    existing_mem = LlmSearchIndex(
        task_ref_name="existing_mem_ref",
        vector_db=vector_db,
        namespace=namespace,
        index=index,
        embedding_model_provider=embedding_provider,
        embedding_model=embedding_model,
        query=episodes.output("top_themes_query"),
        max_results=10,
    )
    existing_json = JsonJQTask(
        task_ref_name="existing_json_ref",
        script=".memories | tojson",
    ).input_parameter("memories", existing_mem.output("result"))

    # Synthesize deduplicated runbook learnings using extended thinking
    consolidate = LlmChatComplete(
        task_ref_name="dream_llm_ref",
        llm_provider=consolidator_provider,
        model=consolidator_model,
        instructions_template=prompt_template,
        template_variables={"date": dream_wf.input("consolidation_date")},
        thinking_token_limit=4096,
        temperature=0.1,
        max_tokens=2000,
        messages=[
            ChatMessage(
                role=Role.USER,
                message=(
                    f"Existing semantic memories:\n{existing_json.output('result')}\n\n"
                    f"Today's episodic traces (including human approval/rejection reasons):\n"
                    f"{episodes_json.output('result')}\n\n"
                    "Distill updated false-positive signatures, team routing facts, and remediation lessons."
                ),
            )
        ],
    )

    # Upsert consolidated learnings with identical embedding model & lineage metadata
    index_mem = LlmIndexText(
        task_ref_name="index_mem_ref",
        vector_db=vector_db,
        namespace=namespace,
        index=index,
        embedding_model=EmbeddingModel(provider=embedding_provider, model=embedding_model),
        doc_id=f"dream-{dream_wf.input('consolidation_date')}",
        text=consolidate.output("result"),
        metadata={
            "consolidated_date": dream_wf.input("consolidation_date"),
            "episode_count": episodes.output("count"),
            "source_workflow_id": "${workflow.workflowId}",
        },
    )

    # Nested list compiles automatically into a parallel FORK_JOIN + JOIN
    dream_wf >> episodes >> [episodes_json, [existing_mem, existing_json]] >> consolidate >> index_mem
    dream_wf.output_parameters(
        {
            "doc_id": f"dream-{dream_wf.input('consolidation_date')}",
            "consolidated_summary": consolidate.output("result"),
            "tokens_used": consolidate.output("tokenUsed"),
        }
    )
    return dream_wf


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "print-def"
    if mode == "print-def":
        wf = build_dream_consolidation_workflow(WorkflowExecutor(Configuration()))
        print(json.dumps(wf.to_workflow_def().to_dict(), indent=2, default=str))
    elif mode == "register":
        executor = OrkesClients().get_workflow_executor()
        wf = build_dream_consolidation_workflow(executor)
        wf.register(overwrite=True)
        print(f"Registered workflow '{wf.name}' v{wf.version}.")
    else:
        raise SystemExit(f"Unknown command {mode!r}; expected print-def | register")


if __name__ == "__main__":
    main()
