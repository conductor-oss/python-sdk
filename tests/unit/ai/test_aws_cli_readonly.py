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


@pytest.mark.parametrize(
    "command",
    [
        # The CLI accepts a shortened option, so a prefix of a blocked one is blocked too.
        "aws sts get-caller-identity --prof admin",
        "aws sts get-caller-identity --endpoint http://example.invalid",
        "aws sts get-caller-identity --endpoint=http://example.invalid",
        "aws ec2 describe-regions --no-sign",
        "aws ec2 describe-regions --cli-input-j {}",
        "aws ec2 describe-regions --profile admin",
    ],
)
def test_blocked_options_are_blocked_also_when_shortened(command):
    assert check_readonly(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "aws lambda get-function --function-name f",
        "aws lambda get-function-configuration --function-name f",
        "aws lambda list-functions",
        "aws ecs describe-task-definition --task-definition t",
        "aws codebuild batch-get-projects --names p",
        "aws glue get-connection --name c",
        "aws glue get-connections",
        "aws athena get-query-results --query-execution-id q",
        "aws cognito-identity get-credentials-for-identity --identity-id i",
        "aws cognito-identity get-open-id-token --identity-id i",
    ],
)
def test_reads_that_return_secrets_or_data_are_blocked(command):
    assert check_readonly(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        # Options that only share a start with a blocked one still pass.
        "aws ec2 describe-instances --no-paginate",
        "aws ec2 describe-instances --cli-binary-format raw-in-base64-out",
        "aws ec2 describe-volumes --max-items 5",
    ],
)
def test_other_options_pass(command):
    assert check_readonly(command) is None
