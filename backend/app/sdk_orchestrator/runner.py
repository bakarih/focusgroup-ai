"""Drive the SDK orchestrator and make it resumable (ADR-0005).

The SDK keeps its own session transcript. Our job is to write the session id
down the moment the SDK announces it, so a process that dies mid-session can
come back and pass resume=session_id. Run status lives in the same SQLite
file as the hand-rolled runs.

The default transport is ClaudeSDKClient, not query(): LangSmith's Agent SDK
integration traces the client class and can't see query() (ADR-0007).
"""

from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, cast

from claude_agent_sdk import ClaudeSDKClient, ResultMessage, Transport
from langsmith import traceable

from app.agent.store import EventStore

RESUME_PROMPT = "You were interrupted. Continue the task from where you left off; don't redo finished steps."


@dataclass
class SdkRunResult:
    run_id: str
    status: str
    session_id: str | None
    final_text: str | None
    cost_usd: float | None = None


async def client_query(
    *, prompt: str, options: Any, transport: Transport | None = None
) -> AsyncGenerator[Any, None]:
    """Send one prompt and yield its response, ending with the ResultMessage.

    The same shape as claude_agent_sdk.query(), on a ClaudeSDKClient that is
    connected for the one response and always disconnected. `transport` swaps
    the CLI subprocess for something else; the tests pass a fake CLI.
    """
    async with ClaudeSDKClient(options=options, transport=transport) as client:
        await client.query(prompt)
        async for message in client.receive_response():
            yield message


def _session_id_of(message: Any) -> str | None:
    if getattr(message, "subtype", None) == "init":
        data = getattr(message, "data", None) or {}
        if data.get("session_id"):
            return data["session_id"]
    return getattr(message, "session_id", None) or None


def _trace_inputs(inputs: dict) -> dict:
    # Chosen, not dumped: never the store, the options (they hold the API key), or a client.
    return {"goal": inputs["goal"], "run_id": inputs["run_id"], "resumed": inputs["resume"] is not None}


def _trace_result(result: SdkRunResult | None) -> dict:
    if result is None:  # the run raised; LangSmith records the error itself
        return {}
    return {
        "status": result.status,
        "session_id": result.session_id,
        "final_text": result.final_text,
        "cost_usd": result.cost_usd,
    }


async def run_sdk(
    goal: str | None,
    *,
    store: EventStore,
    run_id: str | None = None,
    options_factory: Callable[..., Any],
    query_fn: Callable[..., AsyncGenerator[Any, None]] = client_query,
) -> SdkRunResult:
    """Start a run (goal given) or resume one (goal None, run_id given)."""
    existing = store.get_run(run_id) if run_id else None
    if existing is None:
        if goal is None:
            raise KeyError(f"no run {run_id!r} to resume")
        run_id = store.create_run(goal, run_id=run_id, agent="sdk")
    else:
        goal = goal or existing["goal"]
    run_id = cast(str, run_id)  # set by create_run, or it found the existing run
    resume = store.get_sdk_session(run_id)
    return await _drive(
        goal,
        run_id,
        resume,
        store=store,
        options_factory=options_factory,
        query_fn=query_fn,
        langsmith_extra={"metadata": {"run_id": run_id, "agent": "sdk", "resumed": resume is not None}},
    )


@traceable(run_type="chain", name="sdk run", process_inputs=_trace_inputs, process_outputs=_trace_result)
async def _drive(
    goal: str,
    run_id: str,
    resume: str | None,
    *,
    store: EventStore,
    options_factory: Callable[..., Any],
    query_fn: Callable[..., AsyncGenerator[Any, None]],
) -> SdkRunResult:
    """One LangSmith trace per run or resume (ADR-0007). With tracing off this is a plain call."""
    # No saved session means the SDK never got as far as announcing one: start over from the goal.
    prompt = RESUME_PROMPT if resume else goal
    options = options_factory(run_id=run_id, resume=resume)

    session_id = resume
    result: Any = None
    # aclosing: if this loop raises, close the stream (and the CLI connection) here, not in the garbage collector.
    async with aclosing(query_fn(prompt=prompt, options=options)) as messages:
        async for message in messages:
            sid = _session_id_of(message)
            if sid and sid != session_id:
                session_id = sid
                store.save_sdk_session(run_id, sid)  # durable before the next message arrives
            if isinstance(message, ResultMessage):
                result = message

    if result is None:
        store.set_status(run_id, "failed")
        return SdkRunResult(run_id, "failed", session_id, None)
    status = "failed" if result.is_error else "completed"
    store.set_status(run_id, status)
    return SdkRunResult(run_id, status, session_id, result.result, getattr(result, "total_cost_usd", None))
