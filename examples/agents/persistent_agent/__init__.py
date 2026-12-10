"""Persistent Agent reference architecture using Conductor Agents and Workflows-as-Code.

Demonstrates the four production pillars of persistent AI agents:
1. Bounded, multi-tool durable agent compilation (`agent.py`)
2. Proactive lifecycles via cron heartbeats and verified webhooks (`agent.py`, `event_router.py`)
3. Dual-plane memory with nightly sleep-time ("dream") consolidation (`dream_consolidation.py`)
4. Zero-trust deterministic human approval gates (`governance.py`)
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS = {
    "AgentTask": ".governance",
    "build_dream_consolidation_workflow": ".dream_consolidation",
    "build_edr_alert_router": ".event_router",
    "build_governed_investigation_workflow": ".governance",
    "build_secops_steward": ".agent",
    "enrich_asset_owner": ".agent",
    "fetch_daily_agent_episodes": ".dream_consolidation",
    "handle_soc_verdict": ".governance",
    "heartbeat_schedule": ".agent",
    "isolate_host": ".agent",
    "no_secret_leak": ".agent",
    "secops_steward": ".agent",
    "start_governed_investigation": ".governance",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        module = importlib.import_module(_EXPORTS[name], __name__)
        return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
