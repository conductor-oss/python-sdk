"""Unit tests for result types."""

import asyncio
import threading
from unittest.mock import MagicMock

from conductor.ai.agents.result import (
    AgentEvent,
    AgentHandle,
    AgentResult,
    AgentStatus,
    AgentStream,
    AsyncAgentStream,
    EventType,
    FinishReason,
    Status,
    TokenUsage,
    _build_result_from_events,
)


class TestTokenUsage:
    """Test TokenUsage dataclass."""

    def test_defaults(self):
        usage = TokenUsage()
        assert usage.prompt_tokens == 0
        assert usage.completion_tokens == 0
        assert usage.total_tokens == 0

    def test_with_values(self):
        usage = TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150)
        assert usage.prompt_tokens == 100
        assert usage.completion_tokens == 50
        assert usage.total_tokens == 150


class TestAgentResult:
    """Test AgentResult dataclass."""

    def test_defaults(self):
        result = AgentResult()
        assert result.output is None
        assert result.execution_id == ""
        assert result.messages == []
        assert result.tool_calls == []
        assert result.status == "COMPLETED"
        assert result.token_usage is None

    def test_with_values(self):
        result = AgentResult(
            output="Hello!",
            execution_id="wf-123",
            messages=[{"role": "user", "message": "Hi"}],
            tool_calls=[{"name": "test", "input": {}, "output": {}}],
            status="COMPLETED",
        )
        assert result.output == "Hello!"
        assert result.execution_id == "wf-123"
        assert len(result.messages) == 1
        assert len(result.tool_calls) == 1

    def test_with_token_usage(self):
        usage = TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150)
        result = AgentResult(output="Hi", token_usage=usage)
        assert result.token_usage is not None
        assert result.token_usage.total_tokens == 150


class TestAgentStatus:
    """Test AgentStatus dataclass."""

    def test_defaults(self):
        status = AgentStatus()
        assert status.is_complete is False
        assert status.is_running is False
        assert status.is_waiting is False

    def test_running(self):
        status = AgentStatus(is_running=True, status="RUNNING")
        assert status.is_running is True
        assert status.is_complete is False

    def test_waiting(self):
        status = AgentStatus(is_waiting=True, status="PAUSED")
        assert status.is_waiting is True


class TestAgentEvent:
    """Test AgentEvent dataclass."""

    def test_thinking_event(self):
        event = AgentEvent(type=EventType.THINKING, content="Processing...")
        assert event.type == "thinking"
        assert event.content == "Processing..."

    def test_tool_call_event(self):
        event = AgentEvent(
            type=EventType.TOOL_CALL,
            tool_name="get_weather",
            args={"city": "NYC"},
        )
        assert event.type == "tool_call"
        assert event.tool_name == "get_weather"

    def test_done_event(self):
        event = AgentEvent(
            type=EventType.DONE,
            output="Final answer",
            execution_id="wf-123",
        )
        assert event.type == "done"
        assert event.output == "Final answer"

    def test_guardrail_pass_event(self):
        event = AgentEvent(
            type=EventType.GUARDRAIL_PASS,
            guardrail_name="no_pii",
            execution_id="wf-456",
        )
        assert event.type == "guardrail_pass"
        assert event.guardrail_name == "no_pii"

    def test_guardrail_fail_event(self):
        event = AgentEvent(
            type=EventType.GUARDRAIL_FAIL,
            guardrail_name="safety_check",
            content="Contains harmful content",
            execution_id="wf-456",
        )
        assert event.type == "guardrail_fail"
        assert event.guardrail_name == "safety_check"
        assert event.content == "Contains harmful content"

    def test_guardrail_name_default_none(self):
        event = AgentEvent(type=EventType.THINKING, content="test")
        assert event.guardrail_name is None


class TestAgentEventArgsSanitisation:
    """Test BUG-P3-01: internal keys stripped from tool call args."""

    def test_strips_agent_state(self):
        event = AgentEvent(
            type=EventType.TOOL_CALL,
            tool_name="search",
            args={"query": "hello", "_agent_state": {"foo": "bar"}},
        )
        assert "_agent_state" not in event.args
        assert event.args == {"query": "hello"}

    def test_strips_method(self):
        event = AgentEvent(
            type=EventType.TOOL_CALL,
            tool_name="search",
            args={"query": "hello", "method": "search"},
        )
        assert "method" not in event.args
        assert event.args == {"query": "hello"}

    def test_strips_both(self):
        event = AgentEvent(
            type=EventType.TOOL_CALL,
            tool_name="search",
            args={"q": "test", "_agent_state": {}, "method": "search"},
        )
        assert event.args == {"q": "test"}

    def test_clean_args_unchanged(self):
        event = AgentEvent(
            type=EventType.TOOL_CALL,
            tool_name="search",
            args={"city": "NYC", "units": "metric"},
        )
        assert event.args == {"city": "NYC", "units": "metric"}

    def test_none_args_stays_none(self):
        event = AgentEvent(type=EventType.THINKING, content="test")
        assert event.args is None

    def test_only_internal_keys_becomes_none(self):
        event = AgentEvent(
            type=EventType.TOOL_CALL,
            tool_name="noop",
            args={"_agent_state": {}, "method": "noop"},
        )
        assert event.args is None


class TestEventType:
    """Test EventType enum."""

    def test_values(self):
        assert EventType.THINKING == "thinking"
        assert EventType.TOOL_CALL == "tool_call"
        assert EventType.TOOL_RESULT == "tool_result"
        assert EventType.HANDOFF == "handoff"
        assert EventType.WAITING == "waiting"
        assert EventType.DONE == "done"
        assert EventType.GUARDRAIL_PASS == "guardrail_pass"
        assert EventType.GUARDRAIL_FAIL == "guardrail_fail"


class TestAgentHandleRespond:
    """Test AgentHandle.respond() delegates to runtime."""

    def test_respond_delegates(self):
        runtime = MagicMock()
        handle = AgentHandle(execution_id="wf-1", runtime=runtime)
        handle.respond({"approved": True})
        runtime.respond.assert_called_once_with("wf-1", {"approved": True})

    def test_approve_uses_respond(self):
        runtime = MagicMock()
        handle = AgentHandle(execution_id="wf-1", runtime=runtime)
        handle.approve()
        runtime.respond.assert_called_once_with("wf-1", {"approved": True})

    def test_reject_uses_respond(self):
        runtime = MagicMock()
        handle = AgentHandle(execution_id="wf-1", runtime=runtime)
        handle.reject("bad idea")
        runtime.respond.assert_called_once_with("wf-1", {"approved": False, "reason": "bad idea"})

    def test_send_uses_respond(self):
        runtime = MagicMock()
        handle = AgentHandle(execution_id="wf-1", runtime=runtime)
        handle.send("hello")
        runtime.respond.assert_called_once_with("wf-1", {"message": "hello"})


class TestAgentHandleDelegation:
    """Test AgentHandle methods that delegate to runtime."""

    def test_get_status(self):
        runtime = MagicMock()
        runtime.get_status.return_value = AgentStatus(is_running=True)
        handle = AgentHandle(execution_id="wf-1", runtime=runtime)
        status = handle.get_status()
        runtime.get_status.assert_called_once_with("wf-1")
        assert status.is_running is True

    def test_pause(self):
        runtime = MagicMock()
        handle = AgentHandle(execution_id="wf-1", runtime=runtime)
        handle.pause()
        runtime.pause.assert_called_once_with("wf-1")

    def test_resume(self):
        runtime = MagicMock()
        handle = AgentHandle(execution_id="wf-1", runtime=runtime)
        handle.resume()
        runtime._resume_workflow.assert_called_once_with("wf-1")

    def test_cancel(self):
        runtime = MagicMock()
        handle = AgentHandle(execution_id="wf-1", runtime=runtime)
        handle.cancel("too slow")
        runtime.cancel.assert_called_once_with("wf-1", "too slow")

    def test_repr(self):
        handle = AgentHandle(execution_id="wf-abc", runtime=MagicMock())
        r = repr(handle)
        assert "AgentHandle" in r
        assert "wf-abc" in r


class TestAgentResultPrintResult:
    """Test AgentResult.print_result()."""

    def test_print_basic(self, capsys):
        result = AgentResult(output="Hello!", execution_id="wf-1")
        result.print_result()
        captured = capsys.readouterr()
        assert "Hello!" in captured.out
        assert "Agent Output" in captured.out
        assert "wf-1" in captured.out

    def test_print_dict_output(self, capsys):
        result = AgentResult(output={"summary": "All good", "score": 95})
        result.print_result()
        captured = capsys.readouterr()
        assert "summary" in captured.out
        assert "All good" in captured.out
        assert "score" in captured.out

    def test_print_with_tool_calls(self, capsys):
        result = AgentResult(
            output="Done",
            tool_calls=[{"name": "search"}, {"name": "calc"}],
        )
        result.print_result()
        captured = capsys.readouterr()
        assert "Tool calls: 2" in captured.out

    def test_print_with_token_usage(self, capsys):
        result = AgentResult(
            output="Done",
            token_usage=TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
        )
        result.print_result()
        captured = capsys.readouterr()
        assert "150 total" in captured.out
        assert "100 prompt" in captured.out
        assert "50 completion" in captured.out

    def test_print_failed_result_shows_error(self, capsys):
        result = AgentResult(
            output=None,
            status=Status.FAILED,
            finish_reason=FinishReason.ERROR,
            error="API key not configured",
        )
        result.print_result()
        captured = capsys.readouterr()
        assert "ERROR: API key not configured" in captured.out


class TestStatusEnum:
    """Test Status enum backward compatibility and values."""

    def test_string_equality(self):
        assert Status.COMPLETED == "COMPLETED"
        assert Status.FAILED == "FAILED"
        assert Status.TERMINATED == "TERMINATED"
        assert Status.TIMED_OUT == "TIMED_OUT"

    def test_is_string_instance(self):
        assert isinstance(Status.COMPLETED, str)

    def test_in_string_check(self):
        assert Status.FAILED in ("FAILED", "TERMINATED")

    def test_all_values(self):
        assert len(Status) == 4


class TestFinishReasonEnum:
    """Test FinishReason enum backward compatibility and values."""

    def test_string_equality(self):
        assert FinishReason.STOP == "stop"
        assert FinishReason.LENGTH == "LENGTH"
        assert FinishReason.ERROR == "error"
        assert FinishReason.CANCELLED == "cancelled"
        assert FinishReason.TIMEOUT == "timeout"
        assert FinishReason.GUARDRAIL == "guardrail"
        assert FinishReason.TOOL_CALLS == "tool_calls"

    def test_is_string_instance(self):
        assert isinstance(FinishReason.STOP, str)

    def test_rejected_value(self):
        assert FinishReason.REJECTED == "rejected"

    def test_all_values(self):
        assert len(FinishReason) == 9


class TestAgentResultProperties:
    """Test is_success / is_failed convenience properties."""

    def test_is_success_on_completed(self):
        result = AgentResult(status=Status.COMPLETED)
        assert result.is_success is True
        assert result.is_failed is False

    def test_is_failed_on_failed(self):
        result = AgentResult(status=Status.FAILED)
        assert result.is_success is False
        assert result.is_failed is True

    def test_is_failed_on_terminated(self):
        result = AgentResult(status=Status.TERMINATED)
        assert result.is_failed is True

    def test_is_failed_on_timed_out(self):
        result = AgentResult(status=Status.TIMED_OUT)
        assert result.is_failed is True

    def test_backward_compat_status_string(self):
        result = AgentResult(status="COMPLETED")
        assert result.status == "COMPLETED"
        assert result.status == Status.COMPLETED

    def test_is_rejected_true(self):
        result = AgentResult(
            status=Status.COMPLETED,
            finish_reason=FinishReason.REJECTED,
        )
        assert result.is_rejected is True
        assert result.is_success is True
        assert result.is_failed is False

    def test_is_rejected_false(self):
        result = AgentResult(
            status=Status.COMPLETED,
            finish_reason=FinishReason.STOP,
        )
        assert result.is_rejected is False


class TestBuildResultFromEvents:
    """Test that _build_result_from_events sets finish_reason and error."""

    def test_done_event_sets_stop(self):
        handle = AgentHandle(execution_id="wf-1", runtime=MagicMock())
        events = [AgentEvent(type=EventType.DONE, output="Hello")]
        result = _build_result_from_events(events, handle)
        assert result.status == Status.COMPLETED
        assert result.finish_reason == FinishReason.STOP
        assert result.error is None
        # Output is normalized to a dict (BUG-P1-02 fix)
        assert result.output == {"result": "Hello"}

    def test_error_event_sets_failed(self):
        handle = AgentHandle(execution_id="wf-1", runtime=MagicMock())
        events = [AgentEvent(type=EventType.ERROR, content="401 Unauthorized")]
        result = _build_result_from_events(events, handle)
        assert result.status == Status.FAILED
        assert result.finish_reason == FinishReason.ERROR
        assert result.error == "401 Unauthorized"

    def test_guardrail_fail_event(self):
        handle = AgentHandle(execution_id="wf-1", runtime=MagicMock())
        events = [
            AgentEvent(type=EventType.GUARDRAIL_FAIL, content="PII detected"),
        ]
        result = _build_result_from_events(events, handle)
        assert result.status == Status.FAILED
        assert result.finish_reason == FinishReason.GUARDRAIL
        assert result.error == "PII detected"


class TestStreamedResultToolCalls:
    """A streamed result reads its tool calls from the execution, like run()."""

    FROM_EXECUTION = [
        {"name": "server_health", "args": {}, "result": {"healthy": True}},
        {"name": "start_server", "args": {"region": "us-east-1"}, "result": {"status": "RUNNING"}},
    ]

    @staticmethod
    def _events():
        # What the stream carries today: a FORK pair, and no events for the
        # async HTTP and workflow tool calls.
        return [
            AgentEvent(type=EventType.TOOL_CALL, tool_name="FORK"),
            AgentEvent(type=EventType.TOOL_RESULT, tool_name="FORK", result={}),
            AgentEvent(type=EventType.DONE, output="done"),
        ]

    def _handle(self, fetch):
        runtime = MagicMock()
        runtime._fetch_tool_calls = fetch
        return AgentHandle(execution_id="wf-1", runtime=runtime)

    def test_stream_result_uses_the_execution_tool_calls(self):
        fetch = MagicMock(return_value=self.FROM_EXECUTION)
        stream = AgentStream(
            handle=self._handle(None),
            event_iterator=iter(self._events()),
            tool_calls_fetcher=fetch,
        )

        result = stream.get_result()

        assert result.tool_calls == self.FROM_EXECUTION
        fetch.assert_called_once_with("wf-1")

    def test_handle_stream_passes_the_runtime_fetchers(self):
        fetch = MagicMock(return_value=self.FROM_EXECUTION)
        handle = self._handle(fetch)
        handle._runtime._stream_workflow.return_value = iter(self._events())
        usage = TokenUsage(prompt_tokens=3, completion_tokens=2, total_tokens=5)
        handle._runtime._extract_token_usage.return_value = usage

        result = handle.stream().get_result()

        assert result.tool_calls == self.FROM_EXECUTION
        assert result.token_usage == usage

    def test_async_stream_reads_the_tool_calls_off_the_event_loop(self):
        threads = []

        def fetch(execution_id):
            threads.append(threading.get_ident())
            return self.FROM_EXECUTION

        async def stream_events(_execution_id):
            for event in self._events():
                yield event

        handle = self._handle(fetch)
        runtime = handle._runtime
        runtime._stream_workflow_async = stream_events
        runtime._extract_token_usage = MagicMock(return_value=None)

        async def drain():
            return await AsyncAgentStream(handle=handle, runtime=runtime).get_result()

        result = asyncio.run(drain())

        assert result.tool_calls == self.FROM_EXECUTION
        assert threads and threads[0] != threading.get_ident()

    def test_falls_back_to_the_events_when_the_execution_cannot_be_read(self):
        # The fetcher returns None when the read fails.
        result = _build_result_from_events(
            self._events(), self._handle(None), tool_calls_fetcher=MagicMock(return_value=None)
        )

        assert result.tool_calls == [{"name": "FORK", "args": None, "result": {}}]

    def test_without_a_fetcher_the_events_are_used(self):
        result = _build_result_from_events(self._events(), self._handle(None))

        assert result.tool_calls == [{"name": "FORK", "args": None, "result": {}}]


class TestOutputNormalization:
    """Regression tests for BUG-P1-02: output must always be a dict."""

    def test_string_output_wrapped_on_success(self):
        """Non-dict output on success is wrapped in {"result": ...}."""
        handle = AgentHandle(execution_id="wf-1", runtime=MagicMock())
        events = [AgentEvent(type=EventType.DONE, output="Hello world")]
        result = _build_result_from_events(events, handle)
        assert isinstance(result.output, dict)
        assert result.output == {"result": "Hello world"}

    def test_dict_output_preserved(self):
        """Dict output is returned as-is."""
        handle = AgentHandle(execution_id="wf-1", runtime=MagicMock())
        events = [AgentEvent(type=EventType.DONE, output={"result": "ok", "finishReason": "STOP"})]
        result = _build_result_from_events(events, handle)
        assert result.output == {"result": "ok", "finishReason": "STOP"}

    def test_error_string_wrapped(self):
        """Error string output is wrapped in {"error": ..., "status": ...}."""
        handle = AgentHandle(execution_id="wf-1", runtime=MagicMock())
        events = [AgentEvent(type=EventType.ERROR, content="401 Unauthorized")]
        result = _build_result_from_events(events, handle)
        assert isinstance(result.output, dict)
        assert result.output["error"] == "401 Unauthorized"
        assert result.output["status"] == "FAILED"

    def test_none_output_wrapped(self):
        """None output is wrapped in {"result": None}."""
        handle = AgentHandle(execution_id="wf-1", runtime=MagicMock())
        events = []  # No DONE event
        result = _build_result_from_events(events, handle)
        assert isinstance(result.output, dict)
        assert result.output == {"result": None}


class TestExtractFailedTaskReason:
    """_extract_failed_task_reason returns the first FAILED task's reason for diagnosing issue #41."""

    def _call(self, tasks):
        from conductor.ai.agents.runtime.runtime import AgentRuntime
        from unittest.mock import MagicMock

        wf = MagicMock()
        wf.tasks = tasks
        return AgentRuntime._extract_failed_task_reason(wf)

    def _task(self, status, ref="some_task", reason=None):
        t = MagicMock()
        t.status = status
        t.reference_task_name = ref
        t.reason_for_incompletion = reason
        return t

    def test_no_tasks_returns_none(self):
        wf = MagicMock()
        wf.tasks = []
        from conductor.ai.agents.runtime.runtime import AgentRuntime

        assert AgentRuntime._extract_failed_task_reason(wf) is None

    def test_all_completed_returns_none(self):
        tasks = [self._task("COMPLETED"), self._task("COMPLETED")]
        assert self._call(tasks) is None

    def test_failed_task_with_reason(self):
        tasks = [
            self._task("COMPLETED"),
            self._task("FAILED", ref="manager_llm", reason="LLM API returned 429"),
        ]
        result = self._call(tasks)
        assert "manager_llm" in result
        assert "LLM API returned 429" in result

    def test_failed_task_without_reason(self):
        tasks = [self._task("FAILED", ref="calculate", reason=None)]
        result = self._call(tasks)
        assert "calculate" in result
        assert result is not None

    def test_returns_first_failed_task(self):
        tasks = [
            self._task("FAILED", ref="first_fail", reason="timeout"),
            self._task("FAILED", ref="second_fail", reason="another error"),
        ]
        result = self._call(tasks)
        assert "first_fail" in result
        assert "second_fail" not in result

    def test_no_tasks_attribute_returns_none(self):
        from conductor.ai.agents.runtime.runtime import AgentRuntime

        wf = MagicMock(spec=[])  # no .tasks attribute
        assert AgentRuntime._extract_failed_task_reason(wf) is None


class TestParallelOutputNormalization:
    """BUG-P2-02: Parallel strategy output normalized by server."""

    def test_server_normalized_parallel_output_preserved(self):
        """Server-normalized parallel output (result=string, subResults=dict) is preserved."""
        handle = AgentHandle(execution_id="wf-1", runtime=MagicMock())
        # This is the format the server now produces after the INLINE aggregate task
        server_output = {
            "result": "[analyst]: Analysis done\n\n[researcher]: Research done",
            "subResults": {"analyst": "Analysis done", "researcher": "Research done"},
        }
        events = [AgentEvent(type=EventType.DONE, output=server_output)]
        result = _build_result_from_events(events, handle)
        assert isinstance(result.output, dict)
        assert isinstance(result.output["result"], str)
        assert "analyst" in result.output["result"]
        assert result.sub_results == {"analyst": "Analysis done", "researcher": "Research done"}

    def test_single_agent_string_result_no_sub_results(self):
        """Single-agent string result has empty sub_results."""
        handle = AgentHandle(execution_id="wf-1", runtime=MagicMock())
        events = [AgentEvent(type=EventType.DONE, output="Simple answer")]
        result = _build_result_from_events(events, handle)
        assert result.output == {"result": "Simple answer"}
        assert result.sub_results == {}

    def test_handoff_string_result_no_sub_results(self):
        """Handoff string result has empty sub_results."""
        handle = AgentHandle(execution_id="wf-1", runtime=MagicMock())
        events = [AgentEvent(type=EventType.DONE, output={"result": "Handoff answer"})]
        result = _build_result_from_events(events, handle)
        assert result.output == {"result": "Handoff answer"}
        assert result.sub_results == {}

    def test_sub_results_default_empty(self):
        """sub_results defaults to empty dict."""
        result = AgentResult()
        assert result.sub_results == {}

    def test_print_result_shows_sub_results(self, capsys):
        """print_result() displays sub_results when present."""
        result = AgentResult(
            output={"result": "[a]: X\n\n[b]: Y", "subResults": {"a": "X", "b": "Y"}},
            sub_results={"a": "X", "b": "Y"},
        )
        result.print_result()
        captured = capsys.readouterr()
        assert "Per-agent results" in captured.out
        assert "[a]: X" in captured.out
        assert "[b]: Y" in captured.out
