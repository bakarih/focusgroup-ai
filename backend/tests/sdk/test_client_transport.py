"""The runner's default transport: the real ClaudeSDKClient (ADR-0007, decision a),
driven here by a fake CLI. No subprocess, no API key, no model calls."""

import inspect
from functools import partial

import pytest

from app.agent.store import EventStore
from app.sdk_orchestrator.options import build_options
from app.sdk_orchestrator.runner import RESUME_PROMPT, client_query, run_sdk
from tests.sdk.fake_cli import FakeCLI, assistant, init, result, text

PERSONAS = [{"id": "cfo", "name": "Dana the CFO", "description": "Cares about cost and risk."}]


@pytest.fixture
def store(tmp_path):
    s = EventStore(tmp_path / "a.db")
    yield s
    s.close()


def options_for(store, seen=None):
    def factory(*, run_id, resume):
        options = build_options(store=store, run_id=run_id, personas=PERSONAS, resume=resume)
        if seen is not None:
            seen.append(options)
        return options

    return factory


def test_the_default_transport_is_the_sdk_client():
    assert inspect.signature(run_sdk).parameters["query_fn"].default is client_query


async def test_a_run_through_the_real_client_saves_the_session_and_completes(store):
    cli = FakeCLI([init("sess-7"), assistant([text("Recommendation: Option A")], session_id="sess-7"), result(session_id="sess-7")])
    outcome = await run_sdk(
        "Pick a name", store=store, options_factory=options_for(store), query_fn=partial(client_query, transport=cli)
    )
    assert outcome.status == "completed"
    assert outcome.final_text == "Recommendation: Option A"
    assert outcome.cost_usd == 0.01
    assert store.get_sdk_session(outcome.run_id) == "sess-7"
    assert cli.prompts == ["Pick a name"]
    # The real options reached the client: our allowlist hook and the persona subagent were registered.
    assert len(cli.initialize_request["hooks"]["PreToolUse"]) == 1
    assert list(cli.initialize_request["agents"]) == ["persona-cfo"]
    assert cli.is_ready() is False  # the client disconnected


async def test_resuming_through_the_real_client_sends_the_resume_prompt(store):
    first = FakeCLI([init("sess-7"), RuntimeError("the CLI died")])
    with pytest.raises(Exception, match="the CLI died"):
        await run_sdk("Pick a name", store=store, run_id="sdk-1", options_factory=options_for(store),
                      query_fn=partial(client_query, transport=first))
    assert store.get_sdk_session("sdk-1") == "sess-7"
    assert first.is_ready() is False

    seen = []
    second = FakeCLI([init("sess-7"), result(session_id="sess-7")])
    outcome = await run_sdk(None, store=store, run_id="sdk-1", options_factory=options_for(store, seen),
                            query_fn=partial(client_query, transport=second))
    assert outcome.status == "completed"
    assert second.prompts == [RESUME_PROMPT]
    assert seen[0].resume == "sess-7"


async def test_the_client_is_closed_when_the_runner_fails_mid_stream(store, monkeypatch):
    """A failure in the runner's own loop must close the CLI connection in the task
    that opened it (an SDK requirement), not leave it for the garbage collector to
    close later from another task."""
    cli = FakeCLI([init("sess-7"), assistant([text("hi")]), result()])

    def broken(run_id, session_id):
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "save_sdk_session", broken)
    with pytest.raises(RuntimeError, match="disk full"):
        await run_sdk("Pick a name", store=store, options_factory=options_for(store),
                      query_fn=partial(client_query, transport=cli))
    assert cli.closed_in is cli.connected_in


async def test_a_run_that_died_before_its_session_was_known_restarts_from_the_stored_goal(store):
    run_id = store.create_run("Pick a name", agent="sdk")  # created, but no session id was ever saved
    cli = FakeCLI([init("sess-8"), result(session_id="sess-8")])
    outcome = await run_sdk(None, store=store, run_id=run_id, options_factory=options_for(store),
                            query_fn=partial(client_query, transport=cli))
    assert outcome.status == "completed"
    assert cli.prompts == ["Pick a name"]
