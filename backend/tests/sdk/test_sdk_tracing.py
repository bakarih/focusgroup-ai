"""Tracing the Agent SDK orchestrator (ADR-0007, decision a): LangSmith's own
integration on the real ClaudeSDKClient, under a root span that carries our run id.
Checked against a fake LangSmith client and a fake CLI: nothing leaves the process."""

import logging
from functools import partial
from pathlib import Path
from unittest.mock import MagicMock

import claude_agent_sdk
import langsmith
import pytest
from langsmith import tracing_context

from app.agent.store import EventStore
from app.config import settings
from app.sdk_orchestrator.options import build_options
from app.sdk_orchestrator.runner import client_query, run_sdk
from app.sdk_orchestrator.tracing import instrument_agent_sdk
from app.tracing import TracingStatus
from tests.sdk.fake_cli import FakeCLI, HookEvent, assistant, init, result, text, tool_use

BACKEND = Path(__file__).resolve().parents[2]
ON = TracingStatus(True, "test", "on")
OFF = TracingStatus(False, None, "LANGSMITH_TRACING is not set to true")
PERSONAS = [{"id": "cfo", "name": "Dana the CFO", "description": "Cares about cost and risk."}]


@pytest.fixture
def store(tmp_path):
    s = EventStore(tmp_path / "a.db")
    yield s
    s.close()


@pytest.fixture
def ls():
    return MagicMock(spec=langsmith.Client)


@pytest.fixture
def pristine_sdk():
    """LangSmith patches the SDK's classes in place. Put them back after each test."""
    client, tool = claude_agent_sdk.ClaudeSDKClient, claude_agent_sdk.SdkMcpTool
    saved = (client.__init__, client.query, client.receive_messages, tool.__init__)
    yield
    client.__init__, client.query, client.receive_messages, tool.__init__ = saved
    for cls, flag in ((client, "_langsmith_instrumented"), (tool, "_langsmith_handler_patched")):
        if flag in vars(cls):
            delattr(cls, flag)


@pytest.fixture
def instrumented(pristine_sdk):
    assert instrument_agent_sdk(ON) is True


def options_for(store):
    return lambda *, run_id, resume: build_options(store=store, run_id=run_id, personas=PERSONAS, resume=resume)


def started(ls) -> list[dict]:
    return [call.kwargs for call in ls.create_run.call_args_list]


def finished(ls) -> dict:
    return {call.kwargs["run_id"]: call.kwargs for call in ls.update_run.call_args_list}


async def run_traced(store, ls, script, goal="Pick a name", run_id="sdk-1"):
    cli = FakeCLI(script)
    with tracing_context(enabled=True, client=ls, project_name="test"):
        outcome = await run_sdk(goal, store=store, run_id=run_id, options_factory=options_for(store),
                                query_fn=partial(client_query, transport=cli))
    return outcome, cli


# --- turning it on ------------------------------------------------------------


def test_the_sdk_is_left_alone_when_tracing_is_off(pristine_sdk):
    assert instrument_agent_sdk(OFF) is False
    assert not getattr(claude_agent_sdk.ClaudeSDKClient, "_langsmith_instrumented", False)


def test_the_sdk_client_is_instrumented_when_tracing_is_on(pristine_sdk):
    assert instrument_agent_sdk(ON) is True
    assert claude_agent_sdk.ClaudeSDKClient._langsmith_instrumented is True


def test_a_broken_integration_does_not_stop_the_run(pristine_sdk, monkeypatch, caplog):
    def boom(**kwargs):
        raise RuntimeError("integration changed underneath us")

    monkeypatch.setattr("langsmith.integrations.claude_agent_sdk.configure_claude_agent_sdk", boom)
    with caplog.at_level(logging.WARNING):
        assert instrument_agent_sdk(ON) is False
    assert "untraced" in caplog.text


def test_an_integration_that_declines_is_reported_and_does_not_stop_the_run(pristine_sdk, monkeypatch, caplog):
    monkeypatch.setattr("langsmith.integrations.claude_agent_sdk.configure_claude_agent_sdk", lambda: False)
    with caplog.at_level(logging.WARNING):
        assert instrument_agent_sdk(ON) is False
    assert "could not instrument the Agent SDK" in caplog.text


def test_the_smoke_script_instruments_the_sdk_before_it_builds_options():
    source = (BACKEND / "scripts" / "smoke_sdk.py").read_text()
    main = source[source.index("async def main"):]  # past the imports
    assert "instrument_agent_sdk(" in main
    assert main.index("instrument_agent_sdk(") < main.index("build_options(")  # tool handlers are wrapped at creation


# --- what a trace looks like ----------------------------------------------------


async def test_a_run_is_one_trace_under_a_root_span_with_our_run_id(store, ls, instrumented):
    outcome, _ = await run_traced(
        store, ls, [init(), assistant([text("Recommendation: Option A")]), result()]
    )
    assert outcome.status == "completed"

    runs = started(ls)
    root = next(r for r in runs if r["name"] == "sdk run")
    assert root["run_type"] == "chain"
    assert root.get("parent_run_id") is None
    assert root["inputs"] == {"goal": "Pick a name", "run_id": "sdk-1", "resumed": False}
    assert root["extra"]["metadata"]["run_id"] == "sdk-1"  # the id `cli show` takes
    assert root["extra"]["metadata"]["agent"] == "sdk"

    conversation = next(r for r in runs if r["name"] == "claude.conversation")  # LangSmith's integration
    assert conversation["parent_run_id"] == root["id"]
    assert conversation["inputs"]["prompt"] == "Pick a name"
    turn = next(r for r in runs if r["run_type"] == "llm")
    assert turn["parent_run_id"] == conversation["id"]
    assert {r["trace_id"] for r in runs} == {root["id"]}  # one trace

    assert finished(ls)[root["id"]]["outputs"] == {
        "status": "completed", "session_id": "sess-1", "final_text": "Recommendation: Option A", "cost_usd": 0.01,
    }


async def test_a_resumed_run_says_so(store, ls, instrumented):
    store.create_run("Pick a name", run_id="sdk-1", agent="sdk")
    store.save_sdk_session("sdk-1", "sess-1")
    await run_traced(store, ls, [init(), result()], goal=None)
    root = next(r for r in started(ls) if r["name"] == "sdk run")
    assert root["inputs"] == {"goal": "Pick a name", "run_id": "sdk-1", "resumed": True}
    assert root["extra"]["metadata"]["resumed"] is True


async def test_the_api_key_handed_to_the_cli_never_reaches_a_trace(store, ls, instrumented, monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-not-a-real-key")
    seen = []

    def factory(*, run_id, resume):
        seen.append(build_options(store=store, run_id=run_id, personas=PERSONAS, resume=resume))
        return seen[-1]

    with tracing_context(enabled=True, client=ls, project_name="test"):
        await run_sdk("Pick a name", store=store, options_factory=factory,
                      query_fn=partial(client_query, transport=FakeCLI([init(), assistant([text("ok")]), result()])))
    assert seen[0].env == {"ANTHROPIC_API_KEY": "sk-ant-not-a-real-key"}
    assert ls.create_run.call_count >= 3
    assert "sk-ant-not-a-real-key" not in repr(ls.mock_calls)


async def test_our_allowlist_hook_still_decides_after_langsmith_adds_its_own(store, ls, instrumented):
    """LangSmith puts its tracing hooks in front of ours. Ours must still run and still deny."""
    hook_input = {
        "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "rm -rf /"},
        "tool_use_id": "tu_1", "session_id": "sess-1", "transcript_path": "/tmp/t", "cwd": "/tmp",
    }
    outcome, cli = await run_traced(store, ls, [
        init(),
        assistant([tool_use("tu_1", "Bash", {"command": "rm -rf /"})]),
        HookEvent("PreToolUse", hook_input, "tu_1"),
        result("Recommendation: Option A"),
    ])
    assert outcome.status == "completed"

    assert len(cli.hook_outputs) == 2  # LangSmith's hook and ours both answered
    decisions = [o.get("hookSpecificOutput", {}).get("permissionDecision") for o in cli.hook_outputs]
    assert decisions.count("deny") == 1
    audit = store.audit_rows("sdk-1")
    assert [(row["tool"], row["decision"]) for row in audit] == [("Bash", "denied")]

    tool_span = next(r for r in started(ls) if r["run_type"] == "tool")
    assert tool_span["name"] == "Bash"
    assert tool_span["extra"]["metadata"]["tool_call_id"] == "tu_1"


async def test_nothing_is_emitted_when_tracing_is_off(store, ls, pristine_sdk):
    """Off means the SDK is never patched. That matters: once patched, LangSmith's
    integration posts each model turn even with tracing disabled."""
    assert instrument_agent_sdk(OFF) is False
    cli = FakeCLI([init(), assistant([text("ok")]), result()])
    with tracing_context(client=ls):
        outcome = await run_sdk("Pick a name", store=store, options_factory=options_for(store),
                                query_fn=partial(client_query, transport=cli))
    assert outcome.status == "completed"
    assert ls.create_run.call_count == 0
