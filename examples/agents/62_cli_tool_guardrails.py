"""CLI tool with guardrails — safe command execution.

Demonstrates tool-level guardrails on CLI commands. The agent can run
whitelisted commands, but RegexGuardrails on the ``run_command`` tool block
dangerous commands (e.g. ``rm``, ``sudo``) *before* the command executes.

``CliConfig(guardrails=[...])`` attaches the guardrails to the ``run_command``
tool. The server checks each call (position ``"input"``) between the LLM's
tool-call decision and the command. It checks the call as text: a
``Tool: ops_agent_run_command`` line and an ``Arguments:`` line with the
arguments as JSON, for example ``{"command": "rm", "args": ["-rf", "/"]}``
or ``{"command": "rm -rf /"}``. So the patterns match the start of the
command field. If a guardrail fails:

- ``on_fail="raise"`` terminates the workflow immediately
- ``on_fail="retry"`` feeds the rejection back to the LLM so it
  can generate a safer command
- ``on_fail="human"`` pauses for human approval via HITL

This example uses two guardrails:

1. **block_destructive** — ``on_fail="raise"``: hard-blocks ``rm``,
   ``mkfs``, and ``dd`` commands. No retry, no negotiation.
2. **review_sudo** — ``on_fail="retry"``: rejects ``sudo`` commands and
   asks the LLM to try without elevated privileges.

Requirements:
    - Conductor server with LLM support
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api in .env or environment
"""

from settings import settings

from conductor.ai.agents import Agent, AgentRuntime, CliConfig, OnFail, Position, RegexGuardrail

# ── Guardrails ────────────────────────────────────────────────────────

block_destructive = RegexGuardrail(
    patterns=[
        r'"command"\s*:\s*"rm\b',  # rm, with any arguments
        r'"command"\s*:\s*"mkfs\b',  # mkfs, mkfs.ext4, mkfs.xfs, ...
        r'"command"\s*:\s*"dd\b',  # dd
    ],
    mode="block",
    name="block_destructive",
    message="Destructive system commands are not allowed.",
    position=Position.INPUT,  # check the call, before the command runs
    on_fail=OnFail.RAISE,  # hard stop — no retry
)

review_sudo = RegexGuardrail(
    patterns=[r'"command"\s*:\s*"sudo\b'],
    mode="block",
    name="review_sudo",
    message=(
        "Commands requiring sudo are not permitted. "
        "Rewrite the command without elevated privileges."
    ),
    position=Position.INPUT,
    on_fail=OnFail.RETRY,  # LLM gets another chance
    max_retries=2,
)

# ── Agent ─────────────────────────────────────────────────────────────

ops_agent = Agent(
    name="ops_agent",
    model=settings.llm_model,
    instructions=(
        "You are a DevOps assistant. Use the run_command tool to help "
        "the user inspect and manage their system. You can list files, "
        "check disk usage, read logs, and run git commands.\n\n"
        "IMPORTANT: Never use sudo or destructive commands like rm -rf."
    ),
    cli_config=CliConfig(
        allowed_commands=["ls", "cat", "df", "du", "git", "ps", "uname", "wc"],
        timeout=15,
        # On the run_command tool: guardrails on the agent would check the
        # agent's answer and never block a command.
        guardrails=[block_destructive, review_sudo],
    ),
)

# ── Run ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    prompt = "Show me the disk usage summary and list files in the current directory."

    print("=" * 60)
    print("  CLI Tool with Guardrails")
    print("  Allowed: ls, cat, df, du, git, ps, uname, wc")
    print("  Blocked before the command runs: rm, sudo, mkfs, dd")
    print("=" * 60)
    print(f"\nPrompt: {prompt}\n")

    with AgentRuntime() as runtime:
        result = runtime.run(ops_agent, prompt)
        result.print_result()

        # Production pattern:
        # 1. Deploy once during CI/CD:
        # runtime.deploy(ops_agent)
        # CLI alternative:
        # runtime.deploy(agent) from a release script
        #
        # 2. In a separate long-lived worker process:
        # runtime.serve(ops_agent)
