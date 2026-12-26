"""Hierarchical Agents — a coordinator, team leads, and specialists.

Demonstrates:
    - Three levels of agents, each calling the level below with Agent.as_tool()
    - Tools that only the specialists can use

Runs as: passthrough (the whole hierarchy runs in one worker task).
"""

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


@tool
def check_api_health(service: str) -> dict:
    """Check the health status of an API service.

    Args:
        service: Service name: "auth", "payments" or "users".

    Returns:
        Dictionary with health status and metrics.
    """
    services = {
        "auth": {"status": "healthy", "latency_ms": 45, "uptime": "99.99%"},
        "payments": {"status": "degraded", "latency_ms": 350, "uptime": "99.5%"},
        "users": {"status": "healthy", "latency_ms": 28, "uptime": "99.98%"},
    }
    return services.get(service.lower(), {"status": "unknown", "message": f"Service '{service}' not found"})


@tool
def check_error_logs(service: str, hours: int = 1) -> dict:
    """Check recent error logs for a service.

    Args:
        service: Service name: "auth", "payments" or "users".
        hours: Number of hours to look back.

    Returns:
        Dictionary with error log summary.
    """
    logs = {
        "auth": {"errors": 2, "warnings": 5, "top_error": "Token validation timeout"},
        "payments": {"errors": 47, "warnings": 120, "top_error": "Gateway timeout on /charge"},
        "users": {"errors": 0, "warnings": 1, "top_error": "None"},
    }
    return {"service": service, "period_hours": hours, **logs.get(service.lower(), {"errors": -1})}


@tool
def run_security_scan(target: str) -> dict:
    """Run a security vulnerability scan.

    Args:
        target: Target service or endpoint to scan.

    Returns:
        Dictionary with scan results.
    """
    return {
        "target": target,
        "vulnerabilities": {
            "critical": 0,
            "high": 1,
            "medium": 3,
            "low": 7,
        },
        "top_finding": "Outdated TLS 1.1 still enabled on /legacy endpoint",
        "recommendation": "Disable TLS 1.1, enforce TLS 1.3",
    }


@tool
def check_performance_metrics(service: str) -> dict:
    """Get performance metrics for a service.

    Args:
        service: Service name: "auth", "payments" or "users".

    Returns:
        Dictionary with performance data.
    """
    metrics = {
        "auth": {"p50_ms": 22, "p95_ms": 89, "p99_ms": 145, "rps": 1200},
        "payments": {"p50_ms": 180, "p95_ms": 450, "p99_ms": 1200, "rps": 300},
        "users": {"p50_ms": 15, "p95_ms": 45, "p99_ms": 78, "rps": 800},
    }
    return {"service": service, **metrics.get(service.lower(), {"error": "No data"})}


def build_agent():
    # Level 3: specialists with tools
    ops_agent = Agent(
        name="ops_specialist",
        description="Monitors service health and investigates operational issues.",
        model=make_model(),
        system_prompt="Check service health and error logs. Identify issues and their severity.",
        tools=[check_api_health, check_error_logs],
        callback_handler=None,
    )
    security_agent = Agent(
        name="security_specialist",
        description="Runs security scans and identifies vulnerabilities.",
        model=make_model(),
        system_prompt="Run security scans and report findings with recommendations.",
        tools=[run_security_scan],
        callback_handler=None,
    )
    performance_agent = Agent(
        name="performance_specialist",
        description="Analyzes performance metrics and identifies bottlenecks.",
        model=make_model(),
        system_prompt="Check performance metrics and identify latency issues.",
        tools=[check_performance_metrics],
        callback_handler=None,
    )

    # Level 2: team leads
    reliability_lead = Agent(
        name="reliability_team_lead",
        description="Leads the reliability team covering ops and performance.",
        model=make_model(),
        system_prompt=(
            "You lead the reliability team. Coordinate the ops specialist "
            "and performance specialist to investigate service issues. "
            "Provide a consolidated reliability report."
        ),
        tools=[ops_agent.as_tool(), performance_agent.as_tool()],
        callback_handler=None,
    )
    security_lead = Agent(
        name="security_team_lead",
        description="Leads the security team for vulnerability assessment.",
        model=make_model(),
        system_prompt=(
            "You lead the security team. Use the security specialist to "
            "assess vulnerabilities. Provide risk assessment and remediation priorities."
        ),
        tools=[security_agent.as_tool()],
        callback_handler=None,
    )

    # Level 1: coordinator
    return Agent(
        name="strands_platform_coordinator",
        model=make_model(),
        system_prompt=(
            "You are the platform engineering coordinator. When asked to assess "
            "platform health:\n"
            "1. Have the reliability team check service health and performance\n"
            "2. Have the security team assess vulnerabilities\n"
            "3. Compile a comprehensive platform status report\n\n"
            "Prioritize critical issues and provide an executive summary."
        ),
        tools=[reliability_lead.as_tool(), security_lead.as_tool()],
    )


agent = strands_agent(build_agent, name="strands_platform_coordinator")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Give me a full platform health assessment. Focus on the payments service "
            "which seems to be having issues.",
        ).print_result()
