import asyncio

import anthropic
import httpx2 as httpx  # the Anthropic SDK 2.x is built on httpx2
import pytest

from app.agent.context import ContextPolicy
from app.agent.loop import AgentRunner, Budget
from app.agent.store import EventStore
from app.agent.tools import ToolContext, ToolInput, ToolRegistry, ToolSpec
from tests.agent.fakes import FakeLLM, ProcessCrash, stop_response, text_response, tool_use_response


class AddInput(ToolInput):
    a: int
    b: int


class EchoInput(ToolInput):
    text: str


async def add(args: AddInput, ctx: ToolContext) -> dict:
    return {"sum": args.a + args.b}


async def echo(args: EchoInput, ctx: ToolContext) -> str:
    return args.text


@pytest.fixture
def store(tmp_path):
    s = EventStore(tmp_path / "agent.db")
    yield s
    s.close()


def make_registry(store, *, extra=None):
    reg = ToolRegistry(audit=store)
    reg.register(ToolSpec("add", "Add two integers", AddInput, add))
    reg.register(ToolSpec("echo", "Echo text", EchoInput, echo))
    for spec in extra or []:
        reg.register(spec)
    return reg


async def no_sleep(_):
    return None


def make_runner(store, llm, *, allowlist=("add", "echo"), budget=None, policy=None, registry=None):
    return AgentRunner(
        llm=llm,
        registry=registry or make_registry(store),
        store=store,
        system_prompt="You are a test agent.",
        allowlist=set(allowlist),
        budget=budget or Budget(),
        context_policy=policy or ContextPolicy(),
        sleep=no_sleep,
    )


# --- the basic loop ----------------------------------------------------------


async def test_end_turn_without_tools_completes_with_final_text(store):
    llm = FakeLLM([text_response("Option A wins.")])
    result = await make_runner(store, llm).run("Pick one")
    assert result.status == "completed"
    assert result.final_text == "Option A wins."
    assert result.iterations == 1
    assert llm.calls[0]["messages"] == [{"role": "user", "content": "Pick one"}]
    assert llm.calls[0]["system"] == "You are a test agent."


async def test_tool_use_runs_the_tool_and_sends_the_result_back(store):
    llm = FakeLLM([
        tool_use_response([("tu_1", "add", {"a": 2, "b": 3})], text="Adding."),
        text_response("The sum is 5."),
    ])
    result = await make_runner(store, llm).run("What is 2+3?")
    assert result.status == "completed"
    assert result.final_text == "The sum is 5."
    assert result.tool_calls == 1

    second = llm.calls[1]["messages"]
    assert second[1]["role"] == "assistant"
    assert second[1]["content"][1]["type"] == "tool_use"
    tool_result = second[2]["content"][0]
    assert second[2]["role"] == "user"
    assert tool_result["type"] == "tool_result"
    assert tool_result["tool_use_id"] == "tu_1"
    assert '"sum": 5' in tool_result["content"]
    assert tool_result["is_error"] is False


async def test_assistant_content_is_appended_back_unchanged(store):
    """Thinking blocks and every other block go back byte-for-byte: the history is append-only."""
    response = tool_use_response([("tu_1", "echo", {"text": "x"})])
    response.content.insert(0, {"type": "thinking", "thinking": "", "signature": "sig-abc"})
    llm = FakeLLM([response, text_response("done")])
    await make_runner(store, llm).run("go")
    assert llm.calls[1]["messages"][1]["content"] == response.content


async def test_parallel_tool_calls_return_all_results_in_one_message_in_call_order(store):
    order = []

    class SlowInput(ToolInput):
        label: str
        delay: float

    async def slow(args: SlowInput, ctx: ToolContext) -> str:
        await asyncio.sleep(args.delay)
        order.append(args.label)
        return args.label

    reg = make_registry(store, extra=[ToolSpec("slow", "sleep then echo", SlowInput, slow)])
    llm = FakeLLM([
        tool_use_response([
            ("tu_a", "slow", {"label": "first", "delay": 0.05}),
            ("tu_b", "slow", {"label": "second", "delay": 0.0}),
        ]),
        text_response("done"),
    ])
    await make_runner(store, llm, allowlist={"slow"}, registry=reg).run("go")

    assert order == ["second", "first"]  # they really ran concurrently
    results_msg = llm.calls[1]["messages"][2]
    assert [b["tool_use_id"] for b in results_msg["content"]] == ["tu_a", "tu_b"]


async def test_tools_sent_to_the_model_are_only_the_allowlisted_ones(store):
    llm = FakeLLM([text_response("ok")])
    await make_runner(store, llm, allowlist={"add"}).run("go")
    assert [t["name"] for t in llm.calls[0]["tools"]] == ["add"]


async def test_tool_errors_go_back_to_the_model_as_is_error_results(store):
    llm = FakeLLM([
        tool_use_response([("tu_1", "add", {"a": "two", "b": 3})]),
        text_response("I'll fix my arguments."),
    ])
    result = await make_runner(store, llm).run("go")
    assert result.status == "completed"
    block = llm.calls[1]["messages"][2]["content"][0]
    assert block["is_error"] is True


async def test_calling_a_tool_off_the_allowlist_is_refused_not_run(store):
    llm = FakeLLM([tool_use_response([("tu_1", "echo", {"text": "x"})]), text_response("ok")])
    await make_runner(store, llm, allowlist={"add"}).run("go")
    block = llm.calls[1]["messages"][2]["content"][0]
    assert block["is_error"] is True
    assert "not permitted" in block["content"]


# --- stop reasons ------------------------------------------------------------


async def test_pause_turn_is_appended_and_the_loop_continues(store):
    llm = FakeLLM([stop_response("pause_turn", text="still working"), text_response("done")])
    result = await make_runner(store, llm).run("go")
    assert result.status == "completed"
    assert llm.calls[1]["messages"][-1]["role"] == "assistant"


async def test_max_tokens_fails_the_run_as_truncated(store):
    llm = FakeLLM([stop_response("max_tokens", text="half an ans")])
    result = await make_runner(store, llm).run("go")
    assert result.status == "failed"
    assert "max_tokens" in result.reason


async def test_refusal_fails_the_run_with_its_category(store):
    llm = FakeLLM([stop_response("refusal", stop_details={"type": "refusal", "category": "cyber"})])
    result = await make_runner(store, llm).run("go")
    assert result.status == "failed"
    assert "refusal" in result.reason and "cyber" in result.reason


async def test_tool_use_stop_with_no_tool_blocks_fails(store):
    llm = FakeLLM([stop_response("tool_use", text="I will call a tool")])
    result = await make_runner(store, llm).run("go")
    assert result.status == "failed"


async def test_an_unknown_stop_reason_fails_the_run_and_names_it(store):
    llm = FakeLLM([stop_response("something_new")])
    result = await make_runner(store, llm).run("go")
    assert result.status == "failed"
    assert result.reason == "unexpected stop_reason 'something_new'"


# --- budgets: why the loop always terminates -----------------------------------


async def test_max_iterations_stops_a_model_that_never_finishes(store):
    llm = FakeLLM([tool_use_response([(f"tu_{i}", "add", {"a": 1, "b": 1})]) for i in range(10)])
    result = await make_runner(store, llm, budget=Budget(max_iterations=3)).run("go")
    assert result.status == "stopped"
    assert result.reason == "max_iterations"
    assert len(llm.calls) == 3


async def test_max_tool_calls_stops_the_run(store):
    llm = FakeLLM([
        tool_use_response([("a", "add", {"a": 1, "b": 1}), ("b", "add", {"a": 1, "b": 1})]),
        tool_use_response([("c", "add", {"a": 1, "b": 1})]),
    ])
    result = await make_runner(store, llm, budget=Budget(max_tool_calls=2)).run("go")
    assert result.status == "stopped"
    assert result.reason == "max_tool_calls"
    assert result.tool_calls == 2


async def test_max_total_tokens_stops_the_run(store):
    llm = FakeLLM([
        tool_use_response([("a", "add", {"a": 1, "b": 1})], input_tokens=900, output_tokens=200),
        text_response("never reached"),
    ])
    result = await make_runner(store, llm, budget=Budget(max_total_tokens=1000)).run("go")
    assert result.status == "stopped"
    assert result.reason == "max_total_tokens"


async def test_wall_clock_budget_stops_the_run(store):
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0])
    llm = FakeLLM([tool_use_response([("a", "add", {"a": 1, "b": 1})]), text_response("never")])
    runner = make_runner(store, llm, budget=Budget(max_wall_seconds=10))
    runner._clock = lambda: next(ticks)
    result = await runner.run("go")
    assert result.status == "stopped"
    assert result.reason == "max_wall_seconds"


# --- retries -----------------------------------------------------------------


def _rate_limit_error():
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(429, request=request, headers={"retry-after": "0"})
    return anthropic.RateLimitError("rate limited", response=response, body=None)


def _bad_request_error():
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(400, request=request)
    return anthropic.BadRequestError("bad", response=response, body=None)


async def test_transient_api_errors_are_retried(store):
    llm = FakeLLM([_rate_limit_error(), _rate_limit_error(), text_response("ok")])
    result = await make_runner(store, llm).run("go")
    assert result.status == "completed"
    assert len(llm.calls) == 3


async def test_client_errors_are_not_retried_and_fail_the_run(store):
    llm = FakeLLM([_bad_request_error()])
    result = await make_runner(store, llm).run("go")
    assert result.status == "failed"
    assert len(llm.calls) == 1
    assert "BadRequestError" in result.reason


# --- context budget ----------------------------------------------------------


async def test_every_request_stays_under_the_context_budget_and_the_peak_is_recorded(store):
    big = "z" * 3000  # ~750 tokens per tool result
    llm = FakeLLM(
        [tool_use_response([(f"tu_{i}", "echo", {"text": big})]) for i in range(6)]
        + [text_response("done")]
    )
    policy = ContextPolicy(max_context_tokens=2000)
    result = await make_runner(store, llm, policy=policy).run("Summarize the echoes")
    assert result.status == "completed"
    from app.agent.context import request_tokens

    sizes = [request_tokens(c["system"], c["tools"], c["messages"]) for c in llm.calls]
    assert max(sizes) <= 2000
    assert result.peak_context_tokens == max(sizes)
    kinds = [e.kind for e in store.events(result.run_id)]
    assert "context_compacted" in kinds


async def test_compaction_starts_a_fresh_history_instead_of_editing_old_turns(store):
    big = "z" * 3000
    llm = FakeLLM(
        [tool_use_response([(f"tu_{i}", "echo", {"text": big})]) for i in range(4)]
        + [text_response("done")]
    )
    await make_runner(store, llm, policy=ContextPolicy(max_context_tokens=2000)).run("Goal X")
    compacted_call = next(c for c in llm.calls if "<progress_summary>" in str(c["messages"][0]["content"]))
    first = compacted_call["messages"][0]
    assert first["role"] == "user"
    assert "Goal X" in first["content"]
    # No assistant turn from before the compaction is replayed into the new history.
    earlier_ids = {"tu_0", "tu_1"}
    replayed = [
        b for m in compacted_call["messages"] if m["role"] == "assistant" for b in m["content"]
        if b.get("type") == "tool_use" and b["id"] in earlier_ids
    ]
    assert replayed == []


async def test_run_that_cannot_fit_the_budget_even_after_compaction_stops(store):
    llm = FakeLLM([text_response("never")])
    result = await make_runner(store, llm, policy=ContextPolicy(max_context_tokens=5)).run("go " * 50)
    assert result.status == "stopped"
    assert result.reason == "context_budget"
    assert llm.calls == []


# --- the event log -----------------------------------------------------------


async def test_a_run_writes_a_complete_event_log(store):
    llm = FakeLLM([tool_use_response([("tu_1", "add", {"a": 1, "b": 2})]), text_response("3")])
    result = await make_runner(store, llm).run("go")
    kinds = [e.kind for e in store.events(result.run_id)]
    assert kinds == ["run_started", "llm_response", "tool_started", "tool_completed", "llm_response", "run_completed"]
    assert store.get_run(result.run_id)["status"] == "completed"


async def test_resume_after_compaction_sends_the_compacted_history(store):
    big = "z" * 3000
    policy = ContextPolicy(max_context_tokens=2000)
    llm = FakeLLM([
        tool_use_response([("tu_0", "echo", {"text": big})]),
        tool_use_response([("tu_1", "echo", {"text": big})]),
        tool_use_response([("tu_2", "add", {"a": 1, "b": 1})]),
        ProcessCrash("killed"),
    ])
    with pytest.raises(ProcessCrash):
        await make_runner(store, llm, policy=policy).run("Goal X", run_id="r1")
    assert "context_compacted" in [e.kind for e in store.events("r1")]
    before_crash = llm.calls[-1]["messages"]
    assert "<progress_summary>" in before_crash[0]["content"]

    resumed = FakeLLM([text_response("done")])
    result = await make_runner(store, resumed, policy=policy).resume("r1")

    assert result.status == "completed"
    assert resumed.calls[0]["messages"] == before_crash
