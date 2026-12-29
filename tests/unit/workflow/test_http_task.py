import pytest

from conductor.client.http.api_client import ApiClient
from conductor.client.workflow.task.http_task import HttpTask


@pytest.mark.parametrize("method", [None, "POST"])
def test_http_task_defaults_method_without_modifying_the_request(method):
    request = {"uri": "https://example.com/tasks", "headers": {"Accept": ["application/json"]}}
    if method is not None:
        request["method"] = method
    original = {"uri": "https://example.com/tasks", "headers": {"Accept": ["application/json"]}}
    if method is not None:
        original["method"] = method

    task = HttpTask("request", request)
    serialized = ApiClient().sanitize_for_serialization(task.to_workflow_task())

    assert request == original
    assert serialized["inputParameters"]["http_request"] == {**original, "method": method or "GET"}
    request["headers"]["Accept"].append("text/plain")
    assert task.input_parameters["http_request"]["headers"]["Accept"] == ["application/json"]
