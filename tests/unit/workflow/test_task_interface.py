import unittest

from conductor.client.workflow.task.do_while_task import LoopTask
from conductor.client.workflow.task.task import (
    TaskInterface,
    get_task_interface_list_as_workflow_task_list,
)
from conductor.client.workflow.task.task_type import TaskType


class CountingTask(TaskInterface):
    calls = 0

    def __init__(self, task_reference_name: str):
        super().__init__(task_reference_name=task_reference_name, task_type=TaskType.SIMPLE)

    def to_workflow_task(self):
        CountingTask.calls += 1
        return super().to_workflow_task()


class Params:
    def __init__(self):
        self.items = [1, 2]


class TestTaskInterface(unittest.TestCase):
    def setUp(self):
        CountingTask.calls = 0

    def test_task_list_converts_each_task_once(self):
        converted = get_task_interface_list_as_workflow_task_list(CountingTask("a"))
        self.assertEqual(len(converted), 1)
        self.assertEqual(converted[0].task_reference_name, "a")
        self.assertEqual(CountingTask.calls, 1)

    def test_nested_loops_convert_inner_task_once(self):
        task = CountingTask("leaf")
        for depth in range(10):
            task = LoopTask(f"loop_{depth}", iterations=1, tasks=[task])
        task.to_workflow_task()
        self.assertEqual(CountingTask.calls, 1)

    def test_cache_from_constructor(self):
        task = TaskInterface("t", TaskType.SIMPLE, cache_key="k", cache_ttl_second=60)
        cache_config = task.to_workflow_task().cache_config
        self.assertEqual(cache_config.key, "k")
        self.assertEqual(cache_config.ttl_in_second, 60)
        self.assertEqual(task.cache_key, "k")
        self.assertEqual(task.cache_ttl_second, 60)

    def test_no_cache_by_default(self):
        task = TaskInterface("t", TaskType.SIMPLE)
        self.assertIsNone(task.to_workflow_task().cache_config)
        self.assertIsNone(task.cache_key)
        self.assertEqual(task.cache_ttl_second, 0)

    def test_no_cache_when_ttl_is_none(self):
        task = TaskInterface("t", TaskType.SIMPLE, cache_key="k", cache_ttl_second=None)
        self.assertIsNone(task.to_workflow_task().cache_config)

    def test_cache_method_overrides_constructor(self):
        task = TaskInterface("t", TaskType.SIMPLE, cache_key="k", cache_ttl_second=60)
        task.cache("k2", 120)
        cache_config = task.to_workflow_task().cache_config
        self.assertEqual(cache_config.key, "k2")
        self.assertEqual(cache_config.ttl_in_second, 120)

    def test_input_parameters_from_object(self):
        params = Params()
        task = TaskInterface("t", TaskType.SIMPLE, input_parameters=params)
        self.assertEqual(task.input_parameters, {"items": [1, 2]})
        params.items.append(3)
        self.assertEqual(task.input_parameters, {"items": [1, 2]})

    def test_input_parameters_rejects_value_without_dict(self):
        with self.assertRaises(ValueError):
            TaskInterface("t", TaskType.SIMPLE, input_parameters=5)


if __name__ == "__main__":
    unittest.main()
