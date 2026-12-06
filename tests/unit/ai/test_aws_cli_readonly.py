"""Unit tests for the read-only AWS CLI guardrail in examples/agents/_aws_cli_readonly.py."""

import importlib.util
from pathlib import Path

import pytest


def _load_guardrail():
    src = Path(__file__).resolve().parents[3] / "examples" / "agents" / "_aws_cli_readonly.py"
    spec = importlib.util.spec_from_file_location("aws_cli_readonly", src)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_readonly = _load_guardrail().check_readonly


def test_read_passes():
    assert check_readonly("aws ec2 describe-instances --region us-east-1") is None


@pytest.mark.parametrize(
    "command",
    [
        # "help" as an option value must not skip the verb and sensitive-read checks
        "aws ec2 terminate-instances --instance-ids help",
        "aws secretsmanager get-secret-value --secret-id help",
        # help itself is not allowed
        "aws help",
        "aws ec2 help",
        "aws ec2 describe-instances help",
        "aws ec2 describe-instances --help",
    ],
)
def test_help_is_blocked(command):
    assert check_readonly(command) is not None
