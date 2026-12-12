# Termination conditions

**Audience:** authors bounding cost, time, and unsafe open-ended delegation.

## Prerequisites

Set a meaningful `max_turns` and decide which completion signal is safe for the
business operation before selecting an additional termination condition.

Use `MaxMessageTermination`, `StopMessageTermination`, `TextMentionTermination`,
`TokenUsageTermination` or `TimeLimitTermination` to bound agent execution. Conditions compose with `&`
and `|`; pair them with `max_turns` for defense in depth.

Stop a live execution through `AgentHandle` or `AgentClient.stop()`. A stop should
be safe to repeat and must not assume an in-flight external tool call is reversible.

## Token limits

`TokenUsageTermination` limits the tokens of the whole execution, not of one
agent:

- The count covers every LLM call the server runs in the execution: the root
  agent, every sub-agent and agent tool at any depth, and other LLM tasks such
  as LLM guardrails.
- Alone or joined with `|`, on any agent, the server enforces it for the whole
  execution. When several agents set limits, the smallest one applies.
- All agents share the limit, also when they run in parallel. It is not
  divided between them.
- When the count reaches the limit, every running agent loop ends after its
  current turn. The execution ends `COMPLETED`, and its output has
  `limitReason`, for example `Total tokens (10240) >= limit (10000)`.
- Joined with `&`, the server does not enforce it. The termination worker
  evaluates the whole condition with the execution's count, and only that
  agent's loop stops.

```python
from conductor.ai.agents import Agent, AgentRuntime, TokenUsageTermination, agent_tool, tool


@tool
def lookup(topic: str) -> str:
    """Look up notes about a topic."""
    return f"notes about {topic}"


researcher = Agent(
    name="researcher",
    model="openai/gpt-4o-mini",
    instructions="Use lookup to research the topic, then summarize.",
    tools=[lookup],
)
manager = Agent(
    name="manager",
    model="openai/gpt-4o-mini",
    instructions="Ask the researcher about each topic the user names.",
    tools=[agent_tool(researcher)],
    termination=TokenUsageTermination(max_total_tokens=10000),
)

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        result = runtime.run(manager, "Research tides, waves and currents.")
        print(result.status)
```

The limit is not exact:

- The count can pass the limit by up to one turn of each running loop, and one
  turn of each sub-agent that starts after the limit is reached. More agents in
  parallel can pass it by more.
- The LLM calls that are running when the count reaches the limit finish, and
  their tokens count. Most of these tokens are prompt tokens, so a lower
  `max_tokens` does not make the overrun smaller. Expect an overrun of about
  the number of agents that run in parallel, times the prompt size of one of
  their LLM calls. For example, in a research execution with a limit of
  500,000 tokens, two calls with prompts of about 30,000 tokens each were
  running, and the execution stopped at 582,414 tokens.
- To keep the total under a budget, set the limit lower than the budget by
  that amount.
- LLM calls made inside workers are not counted. This includes a `@tool`
  function that calls an LLM API and a framework agent (LangGraph, OpenAI
  Agents, Claude Agent SDK) that runs in a worker.
- The count covers the LLM tasks that the execution still has. A restart or
  rerun of the whole execution removes all tasks, so the count starts again
  from zero. A rerun from a task removes the tasks after it, and their tokens
  no longer count. A retry keeps all tasks, so the count goes on.

## Time limits

`TimeLimitTermination` limits how long the whole execution runs. The time is
the wall-clock time since the earliest task that the root execution still has.
Parallel sub-agents do not add up. The server enforces it the same
way as a token limit: alone or joined with `|`, on any agent, every running
agent loop ends after its current turn, and the execution ends `COMPLETED`
with `limitReason` in its output, for example
`Elapsed seconds (3605) >= limit (3600)`.

```python
from conductor.ai.agents import TimeLimitTermination, TokenUsageTermination

termination = TimeLimitTermination(max_seconds=3600) | TokenUsageTermination(
    max_total_tokens=1_000_000
)
```

- The time can pass the limit by up to one turn. A long LLM call, tool call or
  sub-agent that is running at the limit runs to its end first.
- A restart or rerun of the whole execution removes all tasks, so the time
  starts again. A rerun from a task keeps the tasks before it, and a retry
  keeps all tasks, so the time goes on. The time between a failure and its
  retry also counts.
- Joined with `&`, the termination worker evaluates the condition, with the
  seconds in `context["elapsed_seconds"]`.
- To end the execution at a fixed time, set `timeout_seconds` on the agent.
  The execution then ends `TIMED_OUT`, with no final answer.

## Expected result and failures

A terminal condition ends the durable execution with its recorded reason. If a
tool has already started, stopping the agent does not undo its external side
effect; design compensating work where necessary.

## Next steps

Continue with [multi-agent](multi-agent.md), [reliability](../../reliability.md),
and [agent client control](../reference/client.md).
