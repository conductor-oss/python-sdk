import pytest

from conductor.client.http.api_client import ApiClient
from conductor.client.workflow.task.dynamic_fork_task import DynamicForkTask
from conductor.client.workflow.task.fork_task import ForkTask
from conductor.client.workflow.task.join_task import JoinTask
from conductor.client.workflow.task.simple_task import SimpleTask


@pytest.mark.parametrize("dynamic", [False, True])
def test_nested_fork_serializes_branch_tasks_and_waits_for_inner_join(dynamic):
    if dynamic:
        inner = DynamicForkTask("inner", join_task=JoinTask("inner_join", join_on=[]))
    else:
        inner = ForkTask("inner", [[SimpleTask("work", "work")]], join_on=["work"])
    outer = ForkTask("outer", [[inner]], join_on=["inner_join"])

    tasks = ApiClient().sanitize_for_serialization(outer.to_workflow_task())

    branch = tasks[0]["forkTasks"][0]
    assert [task["taskReferenceName"] for task in branch] == ["inner", "inner_join"]
    assert branch[-1]["type"] == "JOIN"
    assert tasks[0]["joinOn"] == ["inner_join"]
    assert tasks[1]["joinOn"] == ["inner_join"]


def test_simple_fork_still_serializes_each_branch_in_order():
    task = ForkTask("fork", [[SimpleTask("one", "one"), SimpleTask("two", "two")]])

    serialized = ApiClient().sanitize_for_serialization(task.to_workflow_task())

    assert [item["taskReferenceName"] for item in serialized["forkTasks"][0]] == ["one", "two"]
    assert serialized["joinOn"] == ["two"]
