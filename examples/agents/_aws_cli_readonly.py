"""A read-only AWS CLI runner with a code guardrail in front of it.

The guardrail is code, not a model: it parses the command and allows it only
when every part of it is known to be a read. Anything else is blocked before
the CLI runs, and the model is told why.

What passes:
    - one ``aws <service> <operation> [options]`` command, no shell;
    - an operation whose verb is a read (describe-, get-, list-, search-,
      lookup-, filter-, head-, batch-get-, simulate-, validate-, estimate-,
      preview-) or ``s3 ls``;
    - options other than the ones below.

What is blocked:
    - shell syntax outside quotes: pipes, redirects, ``;``, ``&&``, ``$(``
      (inside a quoted ``--query`` the JMESPath ``|``, ``&``, ``>`` and
      backtick literals are fine; nothing is ever run through a shell);
    - any other verb (create-, delete-, put-, update-, start-, stop-, run-,
      modify-, terminate-, wait, ``s3 cp`` ...);
    - ``help`` and ``--help`` anywhere in the command (an option value such as
      ``--instance-ids help`` must not skip the checks; CLI errors already list
      the valid choices);
    - reads whose result is a secret or a credential rather than metadata:
      Secrets Manager values, SSM parameters, passwords, tokens, environment
      variables of functions, tasks and builds, log and object contents, table
      rows and query results. This is a list of known reads, so it cannot be
      complete: the identity's IAM permissions are the real limit;
    - options that change who the CLI is or where it talks to: ``--profile``,
      ``--endpoint-url``, ``--no-sign-request``, ``--no-verify-ssl``,
      ``--ca-bundle``, ``--debug``, also when shortened (the CLI accepts
      ``--prof`` for ``--profile``), and ``file://`` or ``fileb://`` arguments.

Use it from a tool::

    from _aws_cli_readonly import readonly_guard, run_readonly_aws

    @tool(guardrails=[readonly_guard])
    def aws_cli(command: str) -> dict:
        return run_readonly_aws(command)

The tool checks the command again before running it, so the guardrail and
the tool agree even if one of them is bypassed.
"""

import json
import os
import re
import shlex
import subprocess

from conductor.ai.agents import Guardrail, GuardrailResult, OnFail, Position, guardrail

READ_VERBS = (
    "describe", "get", "list", "search", "lookup", "filter", "head",
    "batch-get", "batch-describe", "simulate", "validate", "estimate", "preview",
)
"""An operation is a read when its name starts with one of these."""

SENSITIVE_READS = {
    # (service, operation): what the model would get instead of metadata
    ("secretsmanager", "get-secret-value"): "a secret",
    ("secretsmanager", "batch-get-secret-value"): "secrets",
    ("ssm", "get-parameter"): "a parameter that may be a secret",
    ("ssm", "get-parameters"): "parameters that may be secrets",
    ("ssm", "get-parameters-by-path"): "parameters that may be secrets",
    ("ssm", "get-parameter-history"): "parameter values",
    ("ec2", "get-password-data"): "an instance password",
    ("ecr", "get-login-password"): "a registry credential",
    ("ecr", "get-authorization-token"): "a registry credential",
    ("eks", "get-token"): "a cluster credential",
    ("codeartifact", "get-authorization-token"): "a repository credential",
    ("sts", "get-session-token"): "temporary credentials",
    ("sts", "get-federation-token"): "temporary credentials",
    ("redshift", "get-cluster-credentials"): "database credentials",
    ("lightsail", "get-instance-access-details"): "an instance credential",
    ("lightsail", "get-relational-database-master-user-password"): "a database password",
    ("apigateway", "get-api-keys"): "API keys",
    ("apigateway", "get-api-key"): "an API key",
    ("s3api", "get-object"): "object contents",
    ("s3api", "select-object-content"): "object contents",
    ("dynamodb", "get-item"): "table rows",
    ("dynamodb", "batch-get-item"): "table rows",
    ("logs", "get-log-events"): "log contents",
    ("logs", "filter-log-events"): "log contents",
    ("logs", "get-query-results"): "log contents",
    ("lambda", "get-function"): "a function's environment variables",
    ("lambda", "get-function-configuration"): "a function's environment variables",
    ("lambda", "list-functions"): "every function's environment variables",
    ("ecs", "describe-task-definition"): "a task's environment variables",
    ("codebuild", "batch-get-projects"): "a build's environment variables",
    ("glue", "get-connection"): "a connection password",
    ("glue", "get-connections"): "connection passwords",
    ("athena", "get-query-results"): "query results",
    ("cognito-identity", "get-credentials-for-identity"): "temporary credentials",
    ("cognito-identity", "get-open-id-token"): "an identity token",
}
"""Reads that return data the model should not hold. Cost work needs metadata only."""

BLOCKED_OPTIONS = {
    "--profile": "the identity is fixed by the worker's environment",
    "--endpoint-url": "the CLI must talk to AWS",
    "--no-sign-request": "requests must be signed as the read-only identity",
    "--no-verify-ssl": "TLS stays on",
    "--ca-bundle": "TLS stays on",
    "--debug": "debug output includes request signatures",
    "--cli-input-json": "parameters must be visible on the command line",
    "--cli-input-yaml": "parameters must be visible on the command line",
}

SHELL_OPERATORS = set("|;&<>()")  # a token made only of these is shell syntax, not an argument
MAX_OUTPUT = 40_000  # characters of stdout the model gets; more belongs behind --query


def _argv(command: str) -> list[str]:
    """The command as the CLI would receive it; shell operators outside quotes come out as their own tokens."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


def _blocked_option(option: str) -> str | None:
    """The blocked option *option* names, in full or shortened as the CLI accepts it (--prof)."""
    if not option.startswith("--") or len(option) <= 2:
        return None
    return next((b for b in BLOCKED_OPTIONS if b.startswith(option)), None)


def check_readonly(command: str) -> str | None:
    """Why *command* is not an allowed read-only AWS CLI call, or None when it is."""
    try:
        argv = _argv(command)
    except ValueError as e:
        return f"could not parse the command: {e}"
    if any(set(arg) <= SHELL_OPERATORS or "$(" in arg or "\n" in arg for arg in argv):
        return "shell syntax (pipes, redirects, ';', '&&', '$(') is not allowed; pass one aws command, quote the --query"
    if argv and argv[0] == "aws":
        argv = argv[1:]
    if not argv:
        return "empty command"
    for arg in argv:
        if arg.startswith(("file://", "fileb://")):
            return "file:// and fileb:// arguments are not allowed"
        option = arg.split("=", 1)[0]
        blocked = _blocked_option(option)
        if blocked:
            return f"{blocked} is not allowed: {BLOCKED_OPTIONS[blocked]}"
    if "help" in argv or "--help" in argv:
        return "help is not allowed; run the command and read the error message instead"
    service, operation = [*argv, ""][:2]
    if not service or not operation or service.startswith("-") or operation.startswith("-"):
        return "expected: aws <service> <operation> [options]"
    if service in ("configure", "login", "logout", "sso", "history", "ddb", "deploy", "opsworks-cm"):
        return f"'aws {service}' is not a read"
    if service == "s3":
        return None if operation == "ls" else f"'aws s3 {operation}' is not a read; only 's3 ls' is allowed"
    verb = operation.split("-", 1)[0]
    if operation.startswith("batch-"):
        verb = "-".join(operation.split("-", 2)[:2])
    if verb not in READ_VERBS:
        return f"'{operation}' is not a read operation; allowed verbs: {', '.join(READ_VERBS)}"
    if (service, operation) in SENSITIVE_READS:
        return f"'aws {service} {operation}' returns {SENSITIVE_READS[(service, operation)]}, which this agent must not read"
    return None


GUARDED_TOOL = "aws_cli"
TOOL_CALL_BLOCK = re.compile(r"^Tool: (?P<name>\S+)\nArguments: (?P<args>.*?)\n---", re.M | re.S)


def _commands(content: str) -> list[str]:
    """The aws_cli commands in what the runtime hands a tool guardrail.

    The runtime runs a tool guardrail in two places with two formats: in the tool worker, on the
    tool's own arguments as JSON (``{"command": "..."}``); and in the workflow, once per turn, on every
    tool call of that turn as ``Tool: <name>\\nArguments: <json>\\n---`` blocks. Only aws_cli's
    arguments are ours to judge; other tools' calls pass.
    """
    blocks = TOOL_CALL_BLOCK.findall(content)
    if blocks:
        commands = []
        for name, args in blocks:
            if name == GUARDED_TOOL:
                try:
                    commands.append(str(json.loads(args).get("command", "")))
                except ValueError:
                    commands.append(args)
        return commands
    try:
        return [str(json.loads(content).get("command", ""))]
    except (ValueError, AttributeError):
        return [content]


@guardrail(name="aws_readonly")
def _aws_readonly(content: str) -> GuardrailResult:
    """Allow only read-only AWS CLI commands through the aws_cli tool."""
    for command in _commands(content):
        reason = check_readonly(command)
        if reason:
            return GuardrailResult(passed=False, message=f"blocked, not a read-only command: {reason} (in: {command[:120]})")
    return GuardrailResult(passed=True)


readonly_guard = Guardrail(
    _aws_readonly,
    position=Position.INPUT,
    # Not RAISE: the model gets the reason as the tool's result and can ask for a read instead.
    on_fail=OnFail.RETRY,
    # The runtime compares max_retries with the agent loop's iteration, not with how often this
    # guardrail failed; an agent harness runs for dozens of turns, so keep the comparison out of
    # the way.
    max_retries=10_000,
)


def _scrub(text: str) -> str:
    """Drop the caller ARN from CLI error messages; the code and the action are what matter."""
    return re.sub(r"User: arn:aws:\S+ is not authorized to perform: (\S+)", r"not authorized to perform: \1", text)


def run_readonly_aws(command: str, timeout: int = 90) -> dict:
    """Run one read-only AWS CLI command with the worker's credentials and return its output as data."""
    reason = check_readonly(command)
    if reason:
        return {"error": f"blocked, not a read-only command: {reason}", "blocked": True}
    argv = _argv(command)
    if argv[0] != "aws":
        argv.insert(0, "aws")
    if "--output" not in command:
        argv += ["--output", "json"]
    env = {**os.environ, "AWS_PAGER": ""}
    try:
        proc = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=timeout, env=env)
    except FileNotFoundError:
        return {"error": "the aws CLI is not installed on the worker"}
    except subprocess.TimeoutExpired:
        return {"error": f"timed out after {timeout}s; narrow the call with --query, --max-items or filters"}
    out = {"command": " ".join(argv), "exit_code": proc.returncode}
    stdout = proc.stdout
    if len(stdout) > MAX_OUTPUT:
        out["truncated"] = f"output was {len(stdout)} characters; showing the first {MAX_OUTPUT}. Use --query or --max-items."
        stdout = stdout[:MAX_OUTPUT]
    out["stdout"] = stdout
    if proc.stderr.strip():
        out["stderr"] = _scrub(proc.stderr.strip())[:2000]
    return out
