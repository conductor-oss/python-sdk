# Guardrails

**Audience:** authors defining validation and safety controls for Conductor-agent
input, output, or tool work.

## Prerequisites

Decide whether failure should block, retry, repair, or require human review. Test
both a passing and failing value before deploying a guardrail.

Guardrails validate input or output before it affects the next agent step. Use
`RegexGuardrail`, `LLMGuardrail`, a `Guardrail`, or `@guardrail` for custom logic.
`OnFail` can retry, raise, fix, or request a human decision.

Attach guardrails to an agent or tool, keep custom functions importable by worker
processes, and avoid sending secrets to model-based validation. Test both pass and
failure paths. See [API reference](../reference/api.md).

## Position

What a guardrail checks depends on where you attach it and on its `position`:

| Attached to | `position="input"` | `position="output"` | Not set |
|---|---|---|---|
| An agent | the prompt, checked by this SDK before the run starts | the agent's answer | `"output"` |
| A tool | the tool call, before the tool runs | the tool's result, before the model sees it | `"input"` |

Leave `position` unset unless you mean one of these. The SDK then sends no position,
and the server picks it by where the guardrail is attached. A tool guardrail with
`position="output"` runs after the tool's side effects, so it cannot stop them. For a
human review of a tool call (`on_fail="human"`), leave the position unset.

- The server runs tool guardrails and agent output guardrails. It does not run
  agent-level `"input"` guardrails yet, so this SDK checks them on the client before
  it starts the run.
- Result checks need a Conductor server with conductor-oss/conductor#2049. Older
  servers check every tool guardrail on the call, whatever its position.
- Earlier SDK releases sent `"output"` when no position was set. With a server that
  has #2049, such a tool guardrail checks the result, after the tool runs. Set
  `position="input"` to keep checking the call.
- To guard the commands of the CLI tool, pass the guardrails in
  `CliConfig(guardrails=[...])`. Guardrails on the agent check its answer.

## Patterns

Use `RegexGuardrail` for deterministic format checks, `LLMGuardrail` for semantic
policy checks, and a custom `@guardrail` only when the rule needs application
state. Apply a tool guardrail closest to the side effect; use an agent guardrail
for broad input/output policy. A retry policy is appropriate only when a new model
response can plausibly pass.

## Expected result and failures

Guardrail decisions appear in the execution history. If a model-based guardrail
receives a secret or raw sensitive record, remove that input and validate a
redacted representation instead.

## Next steps

Pair guardrails with [human approval](streaming-hitl.md), [tool policy](tools.md),
and [security guidance](../../security.md).
