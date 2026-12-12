# MCP tools

An agent that uses tools from an MCP server (`weather_server.py`, over stdio). **Runs as:**
passthrough, because an MCP client holds a live connection.

```shell
python mcp_agent.py
```

`strands_agent(build_agent)` passes a module-level function; the worker calls it for every
task, so each task opens its own MCP connection.
