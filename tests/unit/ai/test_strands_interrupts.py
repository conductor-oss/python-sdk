"""A passthrough Strands agent that stops on an interrupt waits for a person and resumes.

Each worker call stands for one iteration of the loop the server compiles: the output of a
paused call, and the person's answer, become the input of the next. Every call builds a new
agent, so nothing is carried over in memory. No server or real model is involved.
"""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("strands")

from strands import Agent, tool
from strands.models import Model
from strands.multiagent import GraphBuilder, Swarm
from strands.session.file_session_manager import FileSessionManager
from strands.vended_interventions.hitl import HumanInTheLoop

from conductor.ai.agents.frameworks import strands as strands_fw
from conductor.ai.agents.frameworks.strands import make_strands_worker

RAN = []  # the tools that ran, in order
SESSIONS = {}


@pytest.fixture(autouse=True)
def _offline():
    RAN.clear()
    with patch.object(strands_fw, "_push_event_nonblocking"):
        yield


@tool
def lookup_order(order_id: str) -> str:
    """Look up an order."""
    RAN.append(f"lookup {order_id}")
    return "shipped"


@tool
def issue_refund(order_id: str, amount: int) -> str:
    """Refund an order."""
    RAN.append(f"refund {order_id}")
    return f"refunded {amount}"


@tool(context=True)
def ask_person(question: str, tool_context) -> str:
    """Ask a person a question."""
    return "answer: " + str(tool_context.interrupt("question", reason=question))


@tool(context=True)
def ask_with_state(tool_context) -> str:
    """Ask a person after storing something JSON can't hold."""
    tool_context.agent.messages[0]["content"].append({"document": {"source": {"bytes": object()}}})
    return str(tool_context.interrupt("question"))


class _Turns(Model):
    """Plays one turn per assistant message so far, so a restored agent goes on where it was."""

    def __init__(self, *turns):
        self.turns = turns

    def update_config(self, **model_config):
        pass

    def get_config(self):
        return {"model_id": "scripted"}

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        raise NotImplementedError
        yield  # pragma: no cover

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        turn = sum(message["role"] == "assistant" for message in messages)
        yield {"messageStart": {"role": "assistant"}}
        if turn < len(self.turns):
            for i, (name, tool_input) in enumerate(self.turns[turn]):
                yield {"contentBlockStart": {"start": {"toolUse": {"name": name, "toolUseId": f"t{turn}-{i}"}}}}
                yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(tool_input)}}}}
                yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            results = [b["toolResult"] for b in messages[-1]["content"] if "toolResult" in b]
            text = "; ".join(block["text"] for result in results for block in result["content"])
            yield {"contentBlockDelta": {"delta": {"text": f"Final: {text}"}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}


LOOKUP_AND_REFUND = [("lookup_order", {"order_id": "A1"}), ("issue_refund", {"order_id": "A1", "amount": 50})]


def _agent(*turns, **kwargs):
    kwargs.setdefault("interventions", [HumanInTheLoop(allowed_tools=["lookup_order", "ask_person", "ask_with_state"])])
    tools = [lookup_order, issue_refund, ask_person, ask_with_state]
    return Agent(name="refunds", model=_Turns(*turns), tools=tools, callback_handler=None, **kwargs)


def build_agent():
    return _agent(LOOKUP_AND_REFUND)


def build_swarm():
    return Swarm([_agent(LOOKUP_AND_REFUND)])


def build_graph():
    builder = GraphBuilder()
    builder.add_node(_agent(LOOKUP_AND_REFUND), "refunds")
    builder.set_execution_timeout(60)
    return builder.build()


def build_two_refunds_in_a_row():
    return _agent(*[[("issue_refund", {"order_id": order, "amount": 5})] for order in ("A1", "B2")])


def build_two_refunds_at_once():
    return _agent([("issue_refund", {"order_id": order, "amount": 5}) for order in ("A1", "B2")])


def build_question():
    return _agent([("ask_person", {"question": "Which size?"})])


def build_two_questions():
    return _agent([("ask_person", {"question": q}) for q in ("Which size?", "Which color?")])


def build_unsavable():
    return _agent([("lookup_order", {"order_id": "A1"})], [("ask_with_state", {})])


def build_with_session(session_id=None):
    manager = FileSessionManager(session_id=session_id, storage_dir=SESSIONS["dir"])
    return _agent(LOOKUP_AND_REFUND, session_manager=manager)


def _call(factory, previous=None, human=None, supports_interrupts=True):
    """Run the worker once, with the input the server's loop gives it."""
    previous = previous or {}
    task = SimpleNamespace(
        task_id="t1",
        workflow_instance_id="wf1",
        runtime_metadata=None,
        input_data={
            "prompt": "Refund order A1",
            "session_id": "s1",
            "supports_interrupts": supports_interrupts,
            "snapshot": previous.get("snapshot"),
            "interrupts": previous.get("interrupts"),
            "human_response": human,
        },
    )
    result = make_strands_worker(factory, "refunds", "http://s/api", "k", "s")(task)
    json.dumps(result.output_data)  # Conductor stores the output as JSON
    return result


def _pause(factory):
    result = _call(factory)
    assert result.status.name == "COMPLETED"
    assert result.output_data["interrupted"] is True
    return result.output_data


@pytest.mark.parametrize("factory", [build_agent, build_swarm, build_graph])
class TestPauseAndResume:
    def test_pauses_before_the_tool_and_shows_what_is_waiting(self, factory):
        paused = _pause(factory)

        assert RAN == ["lookup A1"]
        assert "result" not in paused  # half an answer must not look like the final one
        assert "issue_refund" in paused["pending_tool"]["parameters"]["reason"]
        assert paused["tool_calls"][0]["name"] == paused["pending_tool"]["name"]

    def test_approval_runs_only_the_waiting_tool(self, factory):
        done = _call(factory, _pause(factory), {"approved": True})

        assert done.status.name == "COMPLETED"
        assert not done.output_data.get("interrupted")
        assert "refunded 50" in done.output_data["result"]
        assert RAN == ["lookup A1", "refund A1"]

    def test_rejection_tells_the_model_and_never_runs_the_tool(self, factory):
        done = _call(factory, _pause(factory), {"approved": False, "reason": "too much"})

        assert done.status.name == "COMPLETED"
        assert "CONFIRMATION_FAILED" in done.output_data["result"]
        assert RAN == ["lookup A1"]


def test_can_pause_again_after_an_approval():
    first = _pause(build_two_refunds_in_a_row)
    second = _call(build_two_refunds_in_a_row, first, {"approved": True}).output_data
    assert second["interrupted"] is True
    assert RAN == ["refund A1"]

    done = _call(build_two_refunds_in_a_row, second, {"approved": True})
    assert done.output_data["stop_reason"] == "end_turn"
    assert RAN == ["refund A1", "refund B2"]


def test_one_verdict_covers_every_waiting_tool():
    paused = _pause(build_two_refunds_at_once)
    assert len(paused["interrupts"]) == 2

    _call(build_two_refunds_at_once, paused, {"approved": True})
    assert sorted(RAN) == ["refund A1", "refund B2"]


def test_interrupts_can_be_answered_one_by_one():
    paused = _pause(build_two_refunds_at_once)
    first, second = (interrupt["id"] for interrupt in paused["interrupts"])

    again = _call(build_two_refunds_at_once, paused, {"responses": {first: "y"}}).output_data
    assert [interrupt["id"] for interrupt in again["interrupts"]] == [second]

    done = _call(build_two_refunds_at_once, again, {"responses": {second: "n"}})
    assert done.output_data["stop_reason"] == "end_turn"
    assert RAN == ["refund A1"]


def test_a_free_text_answer_reaches_the_agent():
    done = _call(build_question, _pause(build_question), {"response": "Large"})

    assert done.output_data["result"] == "Final: answer: Large"


@pytest.mark.parametrize("human", [None, {}, {"response": ""}, {"responses": {"unknown": "y"}}])
def test_no_answer_asks_again_without_running_anything(human):
    paused = _pause(build_agent)

    again = _call(build_agent, paused, human)
    assert again.status.name == "COMPLETED"
    assert again.output_data == paused
    assert RAN == ["lookup A1"]


@pytest.mark.parametrize(("verdict", "ran"), [("true", True), ("Yes", True), ("false", False), ("no", False)])
def test_a_verdict_sent_as_text_is_understood(verdict, ran):
    _call(build_agent, _pause(build_agent), {"approved": verdict})

    assert ("refund A1" in RAN) is ran


def test_works_with_a_session_manager(tmp_path):
    SESSIONS["dir"] = str(tmp_path)
    done = _call(build_with_session, _pause(build_with_session), {"approved": True})

    assert "refunded 50" in done.output_data["result"]
    assert RAN == ["lookup A1", "refund A1"]


def test_an_older_server_fails_the_task_instead_of_losing_the_question():
    result = _call(build_agent, supports_interrupts=None)

    assert result.status.name == "FAILED_WITH_TERMINAL_ERROR"
    assert "Upgrade the server" in result.reason_for_incompletion


def test_an_agent_that_cannot_be_saved_fails_without_a_retry():
    result = _call(build_unsavable)

    assert result.status.name == "FAILED_WITH_TERMINAL_ERROR"
    assert "isn't plain JSON" in result.reason_for_incompletion
