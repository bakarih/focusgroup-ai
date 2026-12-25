"""The hand-rolled agent loop (ADR-0001), with replay-based resume (ADR-0002)
and a context budget (ADR-0004).

The loop in one paragraph: send system + tools + messages; append the
response unchanged; if the model asked for tools, run them all concurrently
and send every result back in one user message; repeat until the model ends
its turn or a budget trips. Every step is written to the event log before
the next one starts, so a new process can rebuild the exact same `messages`
from the log and carry on.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from langsmith import traceable

from app.agent.context import (
    ContextPolicy,
    Summarizer,
    compacted_messages,
    deterministic_summary,
    request_tokens,
)
from app.agent.llm import LLMClient, LLMResponse, is_retryable_api_error
from app.agent.retry import retry_async
from app.agent.store import EventStore
from app.agent.tools import ToolContext, ToolRegistry

TERMINAL_KINDS = {"run_completed": "completed", "run_failed": "failed", "run_stopped": "stopped"}


@dataclass
class Budget:
    """Why the loop always terminates: whichever limit trips first ends the run."""

    max_iterations: int = 12
    max_tool_calls: int = 30
    max_total_tokens: int = 400_000
    max_wall_seconds: float = 900.0


@dataclass
class RunResult:
    run_id: str
    status: str  # completed | failed | stopped
    final_text: str | None = None
    reason: str | None = None
    iterations: int = 0
    tool_calls: int = 0
    usage: dict[str, int] = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    peak_context_tokens: int = 0


@dataclass
class _State:
    """Everything the loop needs, rebuilt from the event log on every start or resume."""

    goal: str
    messages: list[dict]
    pending: list[dict] = field(default_factory=list)  # tool_use blocks awaiting results
    results: dict[str, dict] = field(default_factory=dict)  # tool_use_id -> recorded result
    started: set[str] = field(default_factory=set)  # tool_use_ids with a tool_started event
    iterations: int = 0
    usage: dict[str, int] = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    peak: int = 0
    terminal: dict | None = None

    @property
    def total_tokens(self) -> int:
        return self.usage["input_tokens"] + self.usage["output_tokens"]


def _tool_results_message(tool_uses: list[dict], results: dict[str, dict]) -> dict:
    """All results in one user message, in the order the model made the calls."""
    return {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": block["id"],
                "content": results[block["id"]]["content"],
                "is_error": results[block["id"]]["is_error"],
            }
            for block in tool_uses
        ],
    }


def _trace_run_result(result: "RunResult | None") -> dict:
    if result is None:  # the run raised; LangSmith records the error itself
        return {}
    return {
        "status": result.status,
        "reason": result.reason,
        "final_text": result.final_text,
        "iterations": result.iterations,
        "tool_calls": result.tool_calls,
        "usage": result.usage,
        "peak_context_tokens": result.peak_context_tokens,
    }


class AgentRunner:
    def __init__(
        self,
        *,
        llm: LLMClient,
        registry: ToolRegistry,
        store: EventStore,
        system_prompt: str,
        allowlist: set[str],
        budget: Budget | None = None,
        context_policy: ContextPolicy | None = None,
        summarizer: Summarizer = deterministic_summary,
        retry_attempts: int = 4,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        agent_name: str = "moderator",
    ):
        self._llm = llm
        self._registry = registry
        self._store = store
        self._system = system_prompt
        self._allowlist = set(allowlist)
        self._budget = budget or Budget()
        self._policy = context_policy or ContextPolicy()
        self._summarize = summarizer
        self._retry_attempts = retry_attempts
        self._sleep = sleep
        self._clock = clock
        self._agent_name = agent_name

    # --- public API ----------------------------------------------------------

    async def run(self, goal: str, *, run_id: str | None = None) -> RunResult:
        run_id = self._store.create_run(goal, run_id=run_id, agent=self._agent_name)
        self._store.append(run_id, "run_started", {"goal": goal}, idempotency_key=f"{run_id}:started")
        return await self._traced(goal, run_id, resumed=False)

    async def resume(self, run_id: str) -> RunResult:
        run = self._store.get_run(run_id)
        if run is None:
            raise KeyError(f"no run {run_id!r}")
        return await self._traced(run["goal"], run_id, resumed=True)

    # --- tracing (ADR-0007) --------------------------------------------------

    async def _traced(self, goal: str, run_id: str, *, resumed: bool) -> RunResult:
        """One LangSmith trace per run or resume. With tracing off this only calls _drive."""
        return await self._drive_span(
            goal,
            run_id,
            resumed,
            langsmith_extra={
                "name": f"{self._agent_name} run",
                "metadata": {"run_id": run_id, "agent": self._agent_name, "resumed": resumed},
            },
        )

    @traceable(run_type="chain", name="agent run", process_outputs=_trace_run_result)
    async def _drive_span(self, goal: str, run_id: str, resumed: bool) -> RunResult:
        return await self._drive(run_id)

    # --- replay --------------------------------------------------------------

    def _replay(self, run_id: str) -> _State:
        events = self._store.events(run_id)
        goal = next(e.payload["goal"] for e in events if e.kind == "run_started")
        state = _State(goal=goal, messages=[{"role": "user", "content": goal}])
        last_tool_uses: list[dict] = []
        results: dict[str, dict] = {}

        def flush() -> None:
            nonlocal last_tool_uses, results
            if last_tool_uses and all(b["id"] in results for b in last_tool_uses):
                state.messages.append(_tool_results_message(last_tool_uses, results))
                last_tool_uses, results = [], {}

        for event in events:
            p = event.payload
            if event.kind == "llm_response":
                flush()
                state.messages.append({"role": "assistant", "content": p["content"]})
                state.iterations += 1
                for key in state.usage:
                    state.usage[key] += p.get("usage", {}).get(key, 0)
                state.peak = max(state.peak, p.get("request_tokens", 0))
                last_tool_uses = (
                    [b for b in p["content"] if b.get("type") == "tool_use"]
                    if p["stop_reason"] == "tool_use"
                    else []
                )
                results = {}
            elif event.kind == "tool_started":
                state.started.add(p["tool_use_id"])
            elif event.kind == "tool_completed":
                results[p["tool_use_id"]] = {"content": p["content"], "is_error": p["is_error"]}
            elif event.kind == "context_compacted":
                flush()
                state.messages = compacted_messages(goal, p["summary"])
            elif event.kind in TERMINAL_KINDS:
                state.terminal = {"status": TERMINAL_KINDS[event.kind], **p}

        flush()
        if last_tool_uses:  # the crash happened while tools were running
            state.pending = last_tool_uses
            state.results = results
        return state

    # --- the loop ------------------------------------------------------------

    async def _drive(self, run_id: str) -> RunResult:
        state = self._replay(run_id)
        if state.terminal is not None:
            return self._result_from_terminal(run_id, state)

        started_at = self._clock()
        try:
            while True:
                if state.pending:
                    stop = await self._run_tools(run_id, state)
                    if stop:
                        return self._finish(run_id, state, "stopped", reason=stop)
                    continue

                stop = self._check_budget(state, started_at)
                if stop:
                    return self._finish(run_id, state, "stopped", reason=stop)

                tools = self._registry.definitions(self._allowlist)
                size = request_tokens(self._system, tools, state.messages)
                if size > self._policy.max_context_tokens:
                    summary = self._summarize(state.goal, state.messages)
                    self._store.append(run_id, "context_compacted", {"summary": summary, "before_tokens": size})
                    state.messages = compacted_messages(state.goal, summary)
                    size = request_tokens(self._system, tools, state.messages)
                    if size > self._policy.max_context_tokens:
                        return self._finish(run_id, state, "stopped", reason="context_budget")
                state.peak = max(state.peak, size)

                step = state.iterations
                response = await retry_async(
                    partial(self._llm.create, system=self._system, messages=state.messages, tools=tools),
                    attempts=self._retry_attempts,
                    is_retryable=is_retryable_api_error,
                    sleep=self._sleep,
                )
                self._record_response(run_id, step, response, size)
                state.messages.append({"role": "assistant", "content": response.content})
                state.iterations += 1
                for key in state.usage:
                    state.usage[key] += response.usage.get(key, 0)

                outcome = self._handle_stop_reason(state, response)
                if outcome is not None:
                    status, reason, text = outcome
                    return self._finish(run_id, state, status, reason=reason, final_text=text)
        except Exception as exc:  # noqa: BLE001 - any failure becomes a recorded, terminal event
            return self._finish(run_id, state, "failed", reason=f"{type(exc).__name__}: {exc}")

    def _check_budget(self, state: _State, started_at: float) -> str | None:
        if state.iterations >= self._budget.max_iterations:
            return "max_iterations"
        if state.total_tokens >= self._budget.max_total_tokens:
            return "max_total_tokens"
        if self._clock() - started_at >= self._budget.max_wall_seconds:
            return "max_wall_seconds"
        return None

    def _handle_stop_reason(self, state: _State, response: LLMResponse) -> tuple[str, str | None, str | None] | None:
        """None means keep looping; otherwise (status, reason, final_text)."""
        reason = response.stop_reason
        if reason in ("end_turn", "stop_sequence"):
            return ("completed", None, response.text())
        if reason == "tool_use":
            tool_uses = response.tool_uses()
            if not tool_uses:
                return ("failed", "tool_use stop reason with no tool_use blocks", None)
            state.pending, state.results = tool_uses, {}
            return None
        if reason == "pause_turn":
            return None  # the paused turn is already appended; calling again continues it
        if reason == "max_tokens":
            return ("failed", "max_tokens: the response was truncated", None)
        if reason == "refusal":
            category = (response.stop_details or {}).get("category")
            return ("failed", f"refusal: {category or 'unspecified'}", None)
        return ("failed", f"unexpected stop_reason {reason!r}", None)

    async def _run_tools(self, run_id: str, state: _State) -> str | None:
        todo = [b for b in state.pending if b["id"] not in state.results]
        new_calls = [b for b in todo if b["id"] not in state.started]
        if len(state.started) + len(new_calls) > self._budget.max_tool_calls:
            return "max_tool_calls"

        async def run_one(block: dict) -> None:
            tool_use_id = block["id"]
            self._store.append(
                run_id,
                "tool_started",
                {"tool_use_id": tool_use_id, "name": block["name"], "input": block.get("input", {})},
                idempotency_key=f"{run_id}:tool:{tool_use_id}:started",
            )
            state.started.add(tool_use_id)
            ctx = ToolContext(run_id=run_id, tool_use_id=tool_use_id, store=self._store)
            result = await self._registry.execute(block["name"], block.get("input", {}), ctx, self._allowlist)
            recorded = {"content": result.content, "is_error": result.is_error}
            self._store.append(
                run_id,
                "tool_completed",
                {"tool_use_id": tool_use_id, **recorded, "decision": result.decision, "flagged": result.flagged},
                idempotency_key=f"{run_id}:tool:{tool_use_id}:completed",
            )
            state.results[tool_use_id] = recorded

        await asyncio.gather(*(run_one(b) for b in todo))
        state.messages.append(_tool_results_message(state.pending, state.results))
        state.pending, state.results = [], {}
        return None

    # --- recording -----------------------------------------------------------

    def _record_response(self, run_id: str, step: int, response: LLMResponse, request_size: int) -> None:
        self._store.append(
            run_id,
            "llm_response",
            {
                "content": response.content,
                "stop_reason": response.stop_reason,
                "stop_details": response.stop_details,
                "usage": response.usage,
                "model": response.model,
                "request_tokens": request_size,
            },
            idempotency_key=f"{run_id}:llm:{step}",
        )

    def _finish(
        self, run_id: str, state: _State, status: str, *, reason: str | None = None, final_text: str | None = None
    ) -> RunResult:
        kind = {v: k for k, v in TERMINAL_KINDS.items()}[status]
        payload: dict[str, Any] = {
            "final_text": final_text,
            "reason": reason,
            "iterations": state.iterations,
            "tool_calls": len(state.started),
            "usage": dict(state.usage),
            "peak_context_tokens": state.peak,
        }
        self._store.append(run_id, kind, payload, idempotency_key=f"{run_id}:terminal")
        self._store.set_status(run_id, status)
        return RunResult(run_id=run_id, status=status, **payload)

    def _result_from_terminal(self, run_id: str, state: _State) -> RunResult:
        t = state.terminal or {}
        return RunResult(
            run_id=run_id,
            status=t["status"],
            final_text=t.get("final_text"),
            reason=t.get("reason"),
            iterations=t.get("iterations", state.iterations),
            tool_calls=t.get("tool_calls", len(state.started)),
            usage=t.get("usage", dict(state.usage)),
            peak_context_tokens=t.get("peak_context_tokens", state.peak),
        )
