# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `FileClient` and `OrkesClients.get_file_client()`: upload, download, metadata and paged search for Conductor file storage. The client works as a context manager, and its option and result models are immutable. A large upload, from a path or from bytes, goes in parts on S3 and Azure Blob Storage, several parts at a time; to change `multipart_threshold`, `multipart_part_size` or `multipart_concurrency`, construct `OrkesFileClient` directly. Needs a server with file storage enabled; search needs conductor-oss/conductor#1905 (#541)
- `TimeLimitTermination(max_seconds=...)` limits how long the whole execution runs, counted from the earliest task the root execution still has, so a restart or rerun of the whole execution starts the time again. The server enforces it like a token limit: every running agent loop ends after its current turn, and the execution ends `COMPLETED` with `limitReason` in its output. Needs a server with execution time limits. See [termination conditions](docs/agents/concepts/termination.md#time-limits)
- `CliConfig(guardrails=[...])` attaches guardrails to the `run_command` tool that `cli_config` creates. The server checks them on each call before the command runs (position `"input"` or none) or on the command's result (`"output"`). Guardrails on the agent check its answer, so they never blocked a command. See [guardrails](docs/agents/concepts/guardrails.md#position)

### Changed

- `TokenUsageTermination` limits the tokens of the whole execution: the root agent, every sub-agent and agent tool, and other LLM tasks the server runs. Alone or joined with `|`, on any agent, the server enforces it for the whole execution: every running agent loop ends after its current turn, and the execution ends `COMPLETED` with `limitReason` in its output. Before, it counted only the agent's own loop. Needs a server with execution token limits. LLM calls inside workers are not counted. See [termination conditions](docs/agents/concepts/termination.md#token-limits)
- Guardrails have no default position. `Guardrail`, `RegexGuardrail` and `LLMGuardrail` send no position unless you set one, and the server picks it by where the guardrail is attached: on a tool, no position checks the call before the tool runs; on an agent, it checks the answer. Before, every guardrail was sent as `"output"`, which a server with conductor-oss/conductor#2049 reads, on a tool, as a check of the result after the tool ran. `Guardrail.position` is `None` when it is not set. See [guardrails](docs/agents/concepts/guardrails.md#position)
- The tool worker no longer checks the tool's guardrails: the server checks them, on the call before the tool runs and, with conductor-oss/conductor#2049, on the result after it ran. The worker check ran each guardrail a second time, without the server's retry budget or human review. With a server without #2049, a tool guardrail with position `"output"` now checks the call, and nothing checks the result: result checks need a server with #2049
- The combined `{agent}_output_guardrail` worker is no longer registered. The server schedules each custom guardrail under its own name

### Fixed

- An agent with a termination condition and no worker tools (for example a round-robin team with `MaxMessageTermination`) started no workers, so its termination task was never polled and the execution ran until it timed out
- The termination worker gets the server's `token_usage` input, so `TokenUsageTermination` can fire
- A custom guardrail whose function returns no boolean `passed` (a dict, `None`, or `passed="false"`) ends the run with `raise`, as the server does. Before, a truthy value such as `"false"` passed
- The client-side check of an `LLMGuardrail` (agent input guardrails) passes only when the judge returns the boolean `true`, as the server does. Before, `"false"` as text passed

## [2.1.0]

### Added

- Decision routing: `SwitchTask` accepts `evaluator_type = EvaluatorType.DECISION`, and `Agent(strategy=Strategy.ROUTER, router=ToolDef(tool_type="decision", ...))` routes with a decision tool instead of a router agent (#511)
- HTTP/2 auto-fallback: after a protocol error on an HTTP/2 connection, the client switches to HTTP/1.1 for the rest of the process. Opt out with `CONDUCTOR_HTTP2_AUTO_FALLBACK=false` (#410)
- `assert_output_satisfies` is exported from `conductor.ai.agents.testing` (#506)

### Removed

- `TaskType.LAMBDA`. Use `INLINE` (#500)

### Fixed

- `AgentResult.tool_calls` no longer drops or misnames tool calls. A tool task was identified by a `call_` reference-name prefix, which is the LLM provider's tool-call id format — so an Anthropic-backed agent (`toolu_…`) recorded no tool calls at all. Tools are now identified by the task type they compiled to, and named from `_agent_tool_name` (set by the server on every tool kind), `method`, or the task definition. Consequences: `http`, `api`, `mcp`, `agent_tool`, `human` and `pull_workflow_messages` tools now appear at all; media and RAG tools report their own name instead of `generate_image`/`llm_index_text`; and a camelCase worker name is no longer lowercased, so `assert_tool_used(result, "getWeather")` matches
- `AgentResult.events` is now populated by `run()` and `run_async()` for natively-compiled agents, derived from the same execution already fetched for `tool_calls` rather than from an extra call. It was previously only filled in when an `on_event` callback or `stream()` was used, so the eight `conductor.ai.agents.testing` assertions that read events — `assert_no_errors`, `assert_handoff_to`, `assert_events_contain`, `assert_max_turns` and the rest — saw an empty list. Four of them check for *absence* and so passed vacuously, `assert_no_errors` on every eval case (`expect_no_errors` defaults to `True`); `expect_handoff_to`, used by the eval runner's own documented example, failed every time. Framework agents (LangChain, LangGraph, OpenAI Agents, Claude Agent SDK) also derive both fields from their execution's task list now: the whole agent runs inside one passthrough task, but the Claude Agent SDK injects a task per tool call, so those tool calls appear. LangChain and LangGraph publish their steps to the event stream rather than as tasks, so that detail still reaches `on_event` and `stream()` consumers only
- Tool arguments reported on `AgentEvent.args` and in `AgentResult.tool_calls` now agree, and both strip every key Conductor injects — previously `_agent_tool_name`, `_allowed_commands`, `__humanTaskDefinition` and `__conductor_agent_ctx__` leaked into one surface or the other
- OpenAI Agents `@function_tool` tools failed to register with `openai-agents` 0.22+: the SDK picked the framework's wrapper instead of the user's function (#510)

### Security

- Minimum `urllib3` raised to 2.8.0: CVE-2026-44431, CVE-2026-44432, CVE-2026-97687, CVE-2026-97689 (#528)
- `poetry.lock` updated for CVEs in pyjwt, anyio, cryptography, pyasn1, langgraph-sdk, authlib, certifi, joserfc and mcp (CVE-2026-115563) (#528, #536, #544). This affects only this repo's development environment and the harness image; the published package doesn't pin these, so upgrade them in your own environment.

## [2.0.0] - 2026-08-03

### Added

- Worker isolation mode: `CONDUCTOR_WORKER_ISOLATION=thread` runs every worker as a thread instead of a `multiprocessing.Process` (default `process` is unchanged — `spawn` remains the start method). For environments where multiprocessing's fork+exec bootstraps (spawn children, `resource_tracker`) fail, e.g. Firecracker microVM guests. Thread-mode tradeoffs: no per-worker force-kill (shutdown is cooperative), CPU-bound workers share the GIL, and `signal.signal` becomes a no-op off the main thread. Implementation: the Windows-only Process→Thread shim moved to `conductor.client.automator.worker_isolation` (the private `worker_manager._patch_conductor_use_threads_on_windows` helper is removed — the Windows gate calls `apply_thread_isolation()` directly) and now also swaps the logging-relay `Queue` for a plain `queue.Queue`

- Canonical metrics mode: opt-in harmonized metric surface via `WORKER_CANONICAL_METRICS=true` -- [details](METRICS.md#detailed-technical-notes--unreleased)
- `MetricsSettings` gains `clean_directory` and `clean_dead_pids` for opt-in stale `.db` file cleanup (both default to `False`)
- `SchedulerClient` now carries the schedule lifecycle operations itself: `pause(reason=)`, `resume`, `delete`, `run_now`, `preview_next`, `reconcile` (declarative tri-state sync) — with typed errors (`ScheduleNotFound`, `InvalidCronExpression`, ...). `pause_schedule` gains an optional `reason=` (stored by OSS Conductor servers; ignored by Orkes servers)

### Changed

- Allow python-dateutil 3.x and 4.x (it was capped at `<3`).
- **Multiprocessing start method now defaults to `spawn` on all platforms** (was `fork` everywhere except Windows). `fork` caused silently-restarting `SIGSEGV` worker subprocesses on macOS (exitcode `-11`) and fork-with-held-lock deadlocks on POSIX. 
- Legacy metrics emit unchanged by default; no env var required
- `metrics_collector.py` is now a compatibility shim; `from conductor.client.telemetry.metrics_collector import MetricsCollector` continues to work
- `get_schedule` returns a typed `WorkflowSchedule` (or `None` for missing schedules) instead of a raw camelCase dict, matching its declared annotation and [docs/SCHEDULE.md](docs/SCHEDULE.md); dict-consumers should switch to attribute access or `to_dict()`

### Fixed

- Include `langchain-anthropic` in the `agents` extra so the LangGraph Claude example can import `ChatAnthropic`; it is also available as a standalone extra.

- `@worker_task` workers are now picklable, making the decorator path work with the `spawn`/`forkserver` start methods (fixes `TypeError: cannot pickle '_thread.lock' object` and `PicklingError: it's not the same object as ...`; issues #264, #271): `Worker.api_client` is created lazily in the worker process, runtime state (locks, pending async tasks, background loop) is excluded from pickling and rebuilt in the child, and decorated functions are pickled as importable references resolved in the child
- `TaskHandler.start_processes()` no longer hangs the interpreter when a worker fails to start (e.g., unpicklable state under `spawn`); it now cleans up already-started subprocesses and raises with actionable guidance
- Worker processes killed by a signal now log a diagnostic hint (signal number, `PYTHONFAULTHANDLER=1` guidance) instead of restarting silently
- Per-schedule pause/resume now work on both Conductor server families: the client sends `PUT` (the OSS Conductor dialect — the spec-generated `GET` failed there) and transparently falls back to `GET` on a 405 for Orkes servers
- `Agent(model="claude-code/...")` registration no longer crashes with `SpawnSafetyError`/`PicklingError` under the `spawn` start method (top-level or nested as a sub-agent); the tool worker is now built through the same picklable passthrough path already used by other frameworks
