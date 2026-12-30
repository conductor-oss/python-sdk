"""Reading and checking the agent definitions given to agent_harness().

The checks refuse a definition the harness cannot wire, when the agent is built,
with an error that names the agent and says what to do instead. They read the
user's agents and never change them.
"""

from __future__ import annotations

from typing import Any, Iterable, List, Optional, Sequence, Tuple

from conductor.ai.agents.agent import Agent, Strategy
from conductor.ai.agents.harness_tools import DELEGATE
from conductor.ai.agents.tool import get_tool_def


def _name_of(obj: Any) -> Optional[str]:
    try:
        return get_tool_def(obj).name
    except TypeError:
        return None


def tool_names(tools: Sequence[Any]) -> set:
    return {n for n in (_name_of(t) for t in tools) if n}


def nested_agent(obj: Any) -> Optional[Agent]:
    """The agent an ``agent_tool`` wraps, or None for any other tool."""
    try:
        td = get_tool_def(obj)
    except TypeError:
        return None
    if td.tool_type != "agent_tool":
        return None
    return (td.config or {}).get("agent")


def nested_agents(tools: Optional[Iterable[Any]]) -> List[Agent]:
    """The agents wrapped by the agent tools in *tools*."""
    return [a for a in map(nested_agent, tools or ()) if a is not None]


def reachable(agent: Agent) -> List[Agent]:
    """The agents *agent* can call or hand off to."""
    return [*nested_agents(agent.tools), *(agent.agents or [])]


def _all_tool_names(agents: Sequence[Agent]) -> set:
    """The tool names of *agents*, of the sub-agents in their agent tools, and of the
    agents they hand off to, with the names of those sub-agents."""
    known: set = set()
    for agent in agents:
        tools = agent.tools or []
        nested = nested_agents(tools)
        known |= tool_names(tools) | {a.name for a in nested}
        known |= _all_tool_names([*nested, *(agent.agents or [])])
    return known


def _handoff_names(agents: Sequence[Agent], handoffs: Sequence[Agent]) -> set:
    """The names of *handoffs* and of every agent that *agents* or *handoffs*,
    or the agents nested in them, hand off to."""
    names = {h.name for h in handoffs}
    for agent in [*agents, *handoffs]:
        names |= _handoff_names(nested_agents(agent.tools), agent.agents or [])
    return names


def check_no_cycle(agents: Sequence[Agent], path: Tuple[Agent, ...] = ()) -> None:
    """Refuse agents that call or hand off to an agent already above them.

    The server builds a handoff target, and the harness wires a sub-agent, ahead
    of time and inside the agent above it, so a cycle would never end. To go
    back to an earlier agent, define a separate agent for that step.
    """
    for agent in agents:
        if any(agent is above for above in path):
            loop = [a.name for a in path[next(i for i, a in enumerate(path) if a is agent):]]
            raise ValueError(
                f"agents form a cycle: {' -> '.join([*loop, agent.name])}. A handoff or a "
                "call cannot return to an agent above it; define a separate agent for that step."
            )
        check_no_cycle(reachable(agent), (*path, agent))


def check_one_wiring_per_name(agent: Agent) -> None:
    """Refuse an agent the harness would wire with different tools in two places.

    The server keeps one workflow per agent name, so the last one registered would
    replace the other. It happens when one agent is called at two levels and only
    the higher one leaves room for the agents it can call.
    """
    seen: dict = {}

    def walk(a: Agent) -> None:
        for t in a.tools or []:
            nested = nested_agent(t)
            if nested is None:
                continue
            tools = tuple(sorted(tool_names(nested.tools or [])))
            if seen.setdefault(nested.name, tools) != tools:
                raise ValueError(
                    f"agent {nested.name} is called at levels where it gets different tools: "
                    f"the server keeps one workflow per name. Raise max_depth, or use "
                    f"{nested.name} at one level only."
                )
            walk(nested)
        for handoff in a.agents or []:
            walk(handoff)

    walk(agent)


def check_handoff(name: str, agents: Sequence[Agent], strategy: Any) -> None:
    """Refuse an agent whose ``agents`` the harness cannot wire: only a handoff takes over a place.

    With another strategy the server runs the agents as a fixed flow, such as a
    pipeline, and the agents it starts are not taking over: they would look for
    a handoff.md that does not exist and write in the wrong directory.
    """
    if agents and strategy != Strategy.HANDOFF:
        raise ValueError(
            f"agent {name} has agents with strategy {getattr(strategy, 'value', strategy)}; the agent "
            "harness supports only handoff. For a fixed flow, put harness agents in a plain Agent "
            "with that strategy, or in a Conductor workflow."
        )


def check_approval(
    approval: Tuple[str, ...],
    tools: Sequence[Any],
    subagents: Sequence[Agent],
    handoffs: Sequence[Agent] = (),
    delegate: bool = False,
) -> None:
    """Refuse an approval name that matches no tool: a typo would leave the tool unguarded.

    Also refuse the name of an agent that can be handed off to, at any level. It
    could guard only the call: the model could hand the conversation to the
    agent instead, and a handoff does not wait for approval. Approval on the
    tools that agent uses holds either way, because it reaches both.
    """
    handed_off = sorted(set(approval) & _handoff_names(subagents, handoffs))
    if handed_off:
        raise ValueError(
            f"approval cannot guard an agent that can be handed off to: {', '.join(handed_off)}. "
            "A handoff does not wait for approval. Name the tools that agent uses instead, or "
            "make it call-only: subagents, or agent_tool() in a sub-agent's tools."
        )
    known = tool_names(tools) | _all_tool_names([*subagents, *handoffs]) | {s.name for s in subagents}
    if delegate:
        known.add(DELEGATE)
    unknown = sorted(set(approval) - known)
    if unknown:
        raise ValueError(
            f"approval names no tool of the agent or its sub-agents: {', '.join(unknown)}"
        )
