# Strands Agents Conductor-agent examples

These examples run Strands agents through the durable Conductor agent runtime. Install
`conductor-python[strands]` and set `CONDUCTOR_SERVER_URL`.

- `01_translated_agent.py`: a plain agent that the server orchestrates; configure Bedrock on
  the Conductor server.
- `02_passthrough_agent.py`: an agent with hooks and a session manager, run unchanged in a
  worker through `strands_agent()`; the worker needs Bedrock credentials.

See the [Strands Agents guide](../../../docs/agents/frameworks/strands.md) for which agents are
translated and which run as passthrough.
