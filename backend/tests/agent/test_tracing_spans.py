"""The spans the hand-rolled Moderator emits when tracing is on (ADR-0007), checked
against a fake LangSmith client: nothing leaves the process. With tracing off (the
default, and how the rest of the suite runs) the same code paths emit nothing."""

import json
from unittest.mock import MagicMock

import anthropic
import httpx2 as httpx  # the Anthropic SDK 2.x is built on httpx2
import langsmith
import pytest
from langsmith import tracing_context

from app.agent.llm import AnthropicLLM
from app.agent.store import EventStore
from tests.agent.fakes import FakeLLM, text_response, tool_use_response
from tests.agent.test_llm import CANNED
from tests.agent.test_loop import make_runner


@pytest.fixture
def store(tmp_path):
    s = EventStore(tmp_path / "agent.db")
    yield s
    s.close()


@pytest.fixture
def ls():
    return MagicMock(spec=langsmith.Client)


def started(ls) -> list[dict]:
    return [call.kwargs for call in ls.create_run.call_args_list]


def finished(ls) -> dict:
    return {call.kwargs["run_id"]: call.kwargs for call in ls.update_run.call_args_list}


def everything_sent(ls) -> str:
    return repr(ls.mock_calls)


async def test_a_run_is_one_trace_with_each_tool_call_as_a_child(store, ls):
    llm = FakeLLM([
        tool_use_response([("tu_1", "add", {"a": 2, "b": 3}), ("tu_2", "echo", {"text": "hi"})]),
        text_response("Done: 5"),
    ])
    with tracing_context(enabled=True, client=ls, project_name="test"):
        result = await make_runner(store, llm).run("Add things", run_id="run-1")
    assert result.status == "completed"

    runs = started(ls)
    root = next(r for r in runs if r["run_type"] == "chain")
    assert root["name"] == "moderator run"
    assert root.get("parent_run_id") is None
    assert root["inputs"] == {"goal": "Add things", "run_id": "run-1", "resumed": False}
    assert root["extra"]["metadata"]["run_id"] == "run-1"

    tools = {r["name"]: r for r in runs if r["run_type"] == "tool"}
    assert set(tools) == {"add", "echo"}  # parallel calls: both are children of the run
    for span in tools.values():
        assert span["parent_run_id"] == root["id"]
        assert span["trace_id"] == root["id"]
    assert tools["add"]["inputs"] == {"tool": "add", "input": {"a": 2, "b": 3}}
    assert tools["add"]["extra"]["metadata"]["tool_use_id"] == "tu_1"

    done = finished(ls)
    add_out = done[tools["add"]["id"]]["outputs"]
    assert add_out["decision"] == "allowed" and add_out["is_error"] is False
    assert '"sum": 5' in add_out["content"]
    root_out = done[root["id"]]["outputs"]
    assert root_out["status"] == "completed"
    assert root_out["final_text"] == "Done: 5"
    assert root_out["tool_calls"] == 2


async def test_a_refused_tool_call_shows_its_decision(store, ls):
    llm = FakeLLM([tool_use_response([("tu_1", "add", {"a": 1, "b": 1})]), text_response("ok")])
    with tracing_context(enabled=True, client=ls, project_name="test"):
        await make_runner(store, llm, allowlist=("echo",)).run("go")
    span = next(r for r in started(ls) if r["run_type"] == "tool")
    out = finished(ls)[span["id"]]["outputs"]
    assert out["decision"] == "denied"
    assert out["is_error"] is True


async def test_tool_spans_carry_only_the_call_never_the_context_or_store(store, ls):
    llm = FakeLLM([tool_use_response([("tu_1", "add", {"a": 1, "b": 1})]), text_response("ok")])
    with tracing_context(enabled=True, client=ls, project_name="test"):
        await make_runner(store, llm).run("go")
    span = next(r for r in started(ls) if r["run_type"] == "tool")
    assert set(span["inputs"]) == {"tool", "input"}
    assert "EventStore" not in everything_sent(ls)
    assert "ToolContext" not in everything_sent(ls)


async def test_a_resumed_run_is_marked_as_resumed(store, ls):
    await make_runner(store, FakeLLM([text_response("first")])).run("go", run_id="run-2")
    with tracing_context(enabled=True, client=ls, project_name="test"):
        await make_runner(store, FakeLLM([])).resume("run-2")
    root = next(r for r in started(ls) if r["run_type"] == "chain")
    assert root["inputs"] == {"goal": "go", "run_id": "run-2", "resumed": True}


async def test_nothing_is_emitted_when_tracing_is_off(store, ls):
    llm = FakeLLM([tool_use_response([("tu_1", "add", {"a": 1, "b": 1})]), text_response("ok")])
    with tracing_context(client=ls):  # not enabled: falls back to the environment, which is off under pytest
        result = await make_runner(store, llm).run("go")
    assert result.status == "completed"
    assert ls.create_run.call_count == 0
    assert ls.update_run.call_count == 0


async def test_model_calls_are_traced_without_the_api_key(ls):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=CANNED)

    client = anthropic.AsyncAnthropic(
        api_key="sk-ant-SECRET", max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    llm = AnthropicLLM(model="claude-opus-5-5", client=client)
    with tracing_context(enabled=True, client=ls, project_name="test"):
        response = await llm.create(system="sys", messages=[{"role": "user", "content": "hi"}], tools=[])
    assert response.stop_reason == "tool_use"  # tracing didn't change what the loop gets back

    span = next(r for r in started(ls) if r["run_type"] == "llm")
    assert span["inputs"]["model"] == "claude-opus-5-5"
    assert json.dumps(span["inputs"], default=str).count("hi") >= 1
    assert "sk-ant-SECRET" not in everything_sent(ls)
