# Tools

Two `@tool` functions, one with `Annotated` and `Literal` arguments. **Runs as:** translated;
each tool runs as a Conductor worker.

```shell
python tools.py
```

Tools translate when they are module-level, sync, and take JSON arguments. An agent with an
async tool, or one that takes a `ToolContext`, can't be translated; run it with
`strands_agent(build_agent)` instead.
