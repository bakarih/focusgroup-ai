"""The SDK runner with a fake query(): no CLI subprocess, no model calls."""

import pytest
from claude_agent_sdk import ResultMessage, SystemMessage

from app.agent.store import EventStore
from app.sdk_orchestrator.runner import RESUME_PROMPT, run_sdk
from tests.agent.fakes import ProcessCrash


@pytest.fixture
def store(tmp_path):
    s = EventStore(tmp_path / "a.db")
    yield s
    s.close()


def _result(session_id="sess-1", text="Recommendation: Option A", is_error=False):
    return ResultMessage(
        subtype="success", duration_ms=10, duration_api_ms=5, is_error=is_error, num_turns=3,
        session_id=session_id, total_cost_usd=0.01, result=text,
    )


def fake_query(script, seen):
    async def query(*, prompt, options):
        seen.append({"prompt": prompt, "resume": options.resume})
        for item in script:
            if isinstance(item, BaseException):
                raise item
            yield item

    return query


def _options_factory(**kwargs):
    from types import SimpleNamespace

    return SimpleNamespace(resume=kwargs.get("resume"))


async def test_run_saves_the_session_id_as_soon_as_it_is_known(store):
    seen = []
    script = [SystemMessage(subtype="init", data={"session_id": "sess-1"}), _result()]
    result = await run_sdk("Pick a name", store=store, query_fn=fake_query(script, seen), options_factory=_options_factory)
    assert result.status == "completed"
    assert result.final_text == "Recommendation: Option A"
    assert result.session_id == "sess-1"
    assert store.get_sdk_session(result.run_id) == "sess-1"
    assert seen[0] == {"prompt": "Pick a name", "resume": None}


async def test_a_crash_mid_session_resumes_the_same_session(store):
    seen = []
    crashing = [SystemMessage(subtype="init", data={"session_id": "sess-9"}), ProcessCrash("killed")]
    with pytest.raises(ProcessCrash):
        await run_sdk("Pick a name", store=store, run_id="sdk-1", query_fn=fake_query(crashing, seen),
                      options_factory=_options_factory)
    assert store.get_sdk_session("sdk-1") == "sess-9"

    result = await run_sdk(None, store=store, run_id="sdk-1", query_fn=fake_query([_result("sess-9")], seen),
                           options_factory=_options_factory)
    assert result.status == "completed"
    assert seen[1] == {"prompt": RESUME_PROMPT, "resume": "sess-9"}
    assert store.get_run("sdk-1")["status"] == "completed"


async def test_an_error_result_marks_the_run_failed(store):
    seen = []
    result = await run_sdk("go", store=store, query_fn=fake_query([_result(is_error=True, text="budget exceeded")], seen),
                           options_factory=_options_factory)
    assert result.status == "failed"
    assert store.get_run(result.run_id)["status"] == "failed"


async def test_a_stream_without_a_result_is_a_failure(store):
    seen = []
    result = await run_sdk("go", store=store, query_fn=fake_query([], seen), options_factory=_options_factory)
    assert result.status == "failed"


async def test_an_init_message_without_a_session_id_waits_for_a_later_one(store):
    script = [SystemMessage(subtype="init", data={}), _result("sess-2")]
    result = await run_sdk("go", store=store, query_fn=fake_query(script, []), options_factory=_options_factory)
    assert result.session_id == "sess-2"
    assert store.get_sdk_session(result.run_id) == "sess-2"


@pytest.mark.parametrize("run_id", ["nope", None])
async def test_resuming_an_unknown_run_is_an_error_and_starts_nothing(store, run_id):
    seen = []
    with pytest.raises(KeyError, match=f"no run {run_id!r} to resume"):
        await run_sdk(None, store=store, run_id=run_id, query_fn=fake_query([], seen),
                      options_factory=_options_factory)
    assert seen == []
    assert store.list_runs() == []
