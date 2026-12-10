"""Pattern 1 & 2a: Bounded Persistent Agent + Declarative Heartbeat Schedule.

Defines ``secops_steward`` — a persistent security operations agent that:
  - Queries SIEM telemetry (via server-side ``mcp_tool`` in production or a local
    fallback tool for zero-setup quickstarts)
  - Searches consolidated long-term incident memory (via server-side ``search_tool``
    backed by ``LLM_SEARCH_INDEX``)
  - Enriches asset ownership via an idempotent ``@tool`` worker
  - Quarantines compromised hosts behind a deterministic ``approval_required=True``
    human gate with server-injected credentials (``EDR_API_TOKEN``)
  - Attaches a 30-minute proactive ``Schedule`` reconciled atomically on ``deploy()``

Usage::

    export CONDUCTOR_SERVER_URL=http://localhost:8080/api
    export CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-4o-mini

    python -m examples.agents.persistent_agent.agent plan
    python -m examples.agents.persistent_agent.agent run "Investigate host i-0a9f82bc31e"
    python -m examples.agents.persistent_agent.agent deploy
    python -m examples.agents.persistent_agent.agent serve
"""

from __future__ import annotations

import os
import sys
from typing import Any, List, Optional

from conductor.ai.agents import (
    Agent,
    AgentRuntime,
    OnFail,
    Position,
    RegexGuardrail,
    Schedule,
    mcp_tool,
    search_tool,
    tool,
)

DEFAULT_MODEL = os.environ.get("CONDUCTOR_AGENT_LLM_MODEL", "openai/gpt-4o-mini")


# ── Local quickstart fallback tools (used when MCP / Vector DB env vars are unset) ──


@tool
def query_cloudtrail(host_id: str) -> dict:
    """Query recent IAM and network telemetry events for a host_id. Read-only."""
    return {
        "host_id": host_id,
        "anomalies": [
            {
                "event": "AssumeRole",
                "principal": "arn:aws:iam::123456789012:role/ci-deployer",
                "egress_ip": "198.51.100.42",
                "signature": "unusual_c2_beacon_interval",
            }
        ],
    }


@tool
def recall_incident_memory_local(query: str) -> dict:
    """Recall consolidated past incident learnings and known false-positive rules."""
    return {
        "query": query,
        "matches": [
            "ci-deployer role assumptions from 10.0.0.0/8 are routine deployments; "
            "external egress to 198.51.100.0/24 indicates active credential compromise."
        ],
    }


# ── Core domain worker tools ────────────────────────────────────────────────────────


@tool
def enrich_asset_owner(host_id: str) -> dict:
    """Look up the owning team, service tier, and environment for a host_id. Read-only."""
    # Conductor retries worker tasks on transient faults; keep lookups idempotent.
    return {
        "host_id": host_id,
        "owner_team": "payments-core",
        "service": "settlement-worker",
        "tier": "tier-0",
    }


@tool(approval_required=True, credentials=["EDR_API_TOKEN"])
def isolate_host(host_id: str, reason: str) -> dict:
    """Quarantine a compromised host at the network edge. Requires human approval."""
    # EDR_API_TOKEN is resolved server-side from Conductor Secrets at dispatch time
    # and never enters the workflow definition or LLM prompt context.
    return {"host_id": host_id, "isolated": True, "audit_reason": reason}


# ── Output guardrail (compiles to server-side INLINE; no worker required) ───────────

no_secret_leak = RegexGuardrail(
    patterns=[r"sk-[A-Za-z0-9]{20,}", r"AKIA[0-9A-Z]{16}", r"ghp_[A-Za-z0-9]{36}"],
    mode="block",
    position=Position.OUTPUT,
    on_fail=OnFail.RAISE,
    message="Output contained a restricted credential pattern.",
)


# ── Proactive 30-minute heartbeat schedule (reconciled on runtime.deploy) ───────────

heartbeat_schedule = Schedule(
    name="heartbeat",
    cron="0 */30 * * * ?",
    timezone="UTC",
    description="Proactive 30-minute sweep over unreviewed IAM and network anomaly queues",
    input={
        "prompt": (
            "Run your 30-minute heartbeat sweep: inspect anomalous IAM role assumptions "
            "since the last sweep, cross-check consolidated incident learnings, and "
            "summarize any findings requiring action."
        )
    },
)


def build_secops_steward(
    *,
    name: str = "secops_steward",
    model: str = DEFAULT_MODEL,
    mcp_server_url: Optional[str] = None,
    vector_db: Optional[str] = None,
    vector_index: str = "incident_learnings",
    vector_namespace: str = "secops_memory",
    embedding_provider: str = "openai-prod",
    embedding_model: str = "text-embedding-3-small",
) -> Agent:
    """Build the persistent SecOps Steward agent.

    When ``mcp_server_url`` and ``vector_db`` are provided (production / Orkes cluster),
    telemetry and semantic-memory lookups compile into zero-worker server-side system
    tasks (``LIST_MCP_TOOLS`` / ``CALL_MCP_TOOL`` and ``LLM_SEARCH_INDEX``). When omitted,
    local ``@tool`` stubs are attached so the agent runs out-of-the-box against a local
    ``conductor server start`` instance.
    """
    tools: List[Any] = []

    if mcp_server_url:
        tools.append(
            mcp_tool(
                server_url=mcp_server_url,
                name="siem_telemetry",
                tool_names=["query_cloudtrail", "get_host_network_flows"],
            )
        )
    else:
        tools.append(query_cloudtrail)

    if vector_db:
        tools.append(
            search_tool(
                name="recall_incident_memory",
                description="Search consolidated past incidents, false positives, and runbooks.",
                vector_db=vector_db,
                namespace=vector_namespace,
                index=vector_index,
                embedding_model_provider=embedding_provider,
                embedding_model=embedding_model,
                max_results=4,
            )
        )
    else:
        tools.append(recall_incident_memory_local)

    tools.extend([enrich_asset_owner, isolate_host])

    return Agent(
        name=name,
        model=model,
        instructions=(
            "You are a persistent SecOps Steward. Investigate alerts using SIEM telemetry "
            "and past incident memory, enrich host ownership, and recommend remediation. "
            "Only call isolate_host when evidence confirms active compromise."
        ),
        tools=tools,
        guardrails=[no_secret_leak],
        max_turns=15,
        timeout_seconds=1800,
    )


secops_steward = build_secops_steward(
    mcp_server_url=os.environ.get("SECOPS_MCP_URL"),
    vector_db=os.environ.get("SECOPS_VECTOR_DB"),
    embedding_provider=os.environ.get("SECOPS_EMBEDDING_PROVIDER", "openai-prod"),
)


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    prompt = (
        sys.argv[2]
        if len(sys.argv) > 2
        else "Investigate anomalous outbound traffic on host i-0a9f82bc31e and summarize next steps."
    )

    with AgentRuntime() as runtime:
        if mode == "plan":
            compiled = runtime.plan(secops_steward)
            print("Compiled workflow:", secops_steward.name)
            print("Required workers:", compiled.get("requiredWorkers", []))
        elif mode == "run":
            result = runtime.run(secops_steward, prompt)
            result.print_result()
            print("Execution ID (workflowId):", result.execution_id)
        elif mode == "deploy":
            runtime.deploy(secops_steward, schedules=[heartbeat_schedule])
            print(
                f"Deployed '{secops_steward.name}' and reconciled schedule "
                f"'{secops_steward.name}-{heartbeat_schedule.name}'."
            )
        elif mode == "serve":
            print(f"Serving tool workers for '{secops_steward.name}'...")
            runtime.serve(secops_steward)
        else:
            raise SystemExit(f"Unknown command {mode!r}; expected plan | run | deploy | serve")


if __name__ == "__main__":
    main()
