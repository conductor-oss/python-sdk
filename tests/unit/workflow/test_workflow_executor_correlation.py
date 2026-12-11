import unittest
from unittest.mock import create_autospec

from conductor.client.http.models.correlation_ids_search_request import (
    CorrelationIdsSearchRequest,
)
from conductor.client.orkes.orkes_workflow_client import OrkesWorkflowClient
from conductor.client.workflow.executor.workflow_executor import WorkflowExecutor


class TestWorkflowExecutorCorrelation(unittest.TestCase):
    """Regression tests for correlation-id lookups on WorkflowExecutor.

    The executor exposes an ``include_closed`` parameter, but the underlying
    client method is named ``include_completed``. These tests pin the
    forwarding so a mismatched keyword can never ship again (see #508).

    ``create_autospec`` enforces the real client signature, so passing an
    unexpected keyword raises ``TypeError`` -- exactly the failure users hit.
    """

    def setUp(self):
        # Build the executor without running __init__ (which would construct a
        # real OrkesWorkflowClient and open a client), then inject a mock that
        # mirrors the real client signature.
        self.executor = WorkflowExecutor.__new__(WorkflowExecutor)
        self.workflow_client = create_autospec(OrkesWorkflowClient, instance=True)
        self.executor.workflow_client = self.workflow_client

    def test_get_by_correlation_ids_and_names_forwards_include_completed(self):
        batch_request = CorrelationIdsSearchRequest(
            correlation_ids=["c1", "c2"],
            workflow_names=["wf1"],
        )

        self.executor.get_by_correlation_ids_and_names(
            batch_request=batch_request,
            include_closed=True,
            include_tasks=True,
        )

        self.workflow_client.get_by_correlation_ids_in_batch.assert_called_once_with(
            batch_request=batch_request,
            include_completed=True,
            include_tasks=True,
        )

    def test_get_by_correlation_ids_forwards_include_completed(self):
        self.executor.get_by_correlation_ids(
            workflow_name="wf1",
            correlation_ids=["c1"],
            include_closed=True,
            include_tasks=False,
        )

        self.workflow_client.get_by_correlation_ids.assert_called_once_with(
            correlation_ids=["c1"],
            workflow_name="wf1",
            include_tasks=False,
            include_completed=True,
        )


if __name__ == "__main__":
    unittest.main()
