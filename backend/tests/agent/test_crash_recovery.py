"""Crash recovery: kill the run at each dangerous point, resume, and check that
no recorded model response is requested again and no side effect happens twice."""

import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.agent.loop import AgentRunner, Budget
from app.agent.store import EventStore
from app.agent.tools import ToolContext, ToolInput, ToolRegistry, ToolSpec
from tests.agent.fakes import FakeLLM, ProcessCrash, text_response, tool_use_response

BACKEND_DIR = Path(__file__).resolve().parents[2]


class SaveInput(ToolInput):
    body: str


class Ledger:
    """Stands in for an external system with an idempotency-key check (a payments API, a file store)."""

    def __init__(self):
        self.executions = 0
        self.effects: dict[str, str] = {}

    async def save(self, args: SaveInput, ctx: ToolContext) -> dict:
        self.executions += 1
        already = ctx.idempotency_key in self.effects
        self.effects.setdefault(ctx.idempotency_key, args.body)
        return {"saved": True, "already_saved": already}


async def approve(name, args):
    return True


async def no_sleep(_):
    return None


def make_runner(store, llm, ledger, *, crash_in_tool=False):
    reg = ToolRegistry(audit=store, confirm=approve)

    async def handler(args, ctx):
        result = await ledger.save(args, ctx)
        if crash_in_tool:
            raise ProcessCrash("died after the side effect, before recording it")
        return result

    reg.register(ToolSpec("save", "Save a memo", SaveInput, handler, side_effect=True))
    return AgentRunner(
        llm=llm,
        registry=reg,
        store=store,
        system_prompt="test",
        allowlist={"save"},
        budget=Budget(),
        sleep=no_sleep,
    )


SCRIPT = [
    tool_use_response([("tu_save", "save", {"body": "Recommend Option A"})]),
    text_response("Saved the recommendation."),
]


async def test_crash_before_recording_a_model_response_re_requests_only_that_one(tmp_path):
    db = tmp_path / "agent.db"
    ledger = Ledger()

    store = EventStore(db)
    llm1 = FakeLLM([SCRIPT[0], ProcessCrash("died waiting on the model")])
    with pytest.raises(ProcessCrash):
        await make_runner(store, llm1, ledger).run("Save a recommendation", run_id="run-1")
    store.close()

    store = EventStore(db)
    llm2 = FakeLLM([SCRIPT[1]])
    result = await make_runner(store, llm2, ledger).resume("run-1")
    assert result.status == "completed"
    assert len(llm2.calls) == 1  # step 1 was recorded, so only step 2 is requested
    assert ledger.executions == 1
    # The resumed request carries the exact history the first process had built.
    assert llm2.calls[0]["messages"][1]["content"] == SCRIPT[0].content
    store.close()


async def test_crash_inside_a_side_effecting_tool_does_not_repeat_the_effect(tmp_path):
    db = tmp_path / "agent.db"
    ledger = Ledger()

    store = EventStore(db)
    with pytest.raises(ProcessCrash):
        await make_runner(store, FakeLLM([SCRIPT[0]]), ledger, crash_in_tool=True).run("go", run_id="run-2")
    kinds = [e.kind for e in store.events("run-2")]
    assert kinds[-1] == "tool_started"  # started, never recorded as completed
    store.close()

    store = EventStore(db)
    llm2 = FakeLLM([SCRIPT[1]])
    result = await make_runner(store, llm2, ledger).resume("run-2")
    assert result.status == "completed"
    assert ledger.executions == 2  # at-least-once execution...
    assert len(ledger.effects) == 1  # ...exactly-once effect, thanks to the idempotency key
    assert '"already_saved": true' in llm2.calls[0]["messages"][2]["content"][0]["content"]
    kinds = [e.kind for e in store.events("run-2")]
    assert kinds.count("tool_started") == 1  # the idempotent append did not duplicate it
    store.close()


async def test_crash_after_tool_completed_does_not_run_the_tool_again(tmp_path):
    db = tmp_path / "agent.db"
    ledger = Ledger()

    store = EventStore(db)
    llm1 = FakeLLM([SCRIPT[0], ProcessCrash("died before the next model call")])
    with pytest.raises(ProcessCrash):
        await make_runner(store, llm1, ledger).run("go", run_id="run-3")
    store.close()

    store = EventStore(db)
    result = await make_runner(store, FakeLLM([SCRIPT[1]]), ledger).resume("run-3")
    assert result.status == "completed"
    assert ledger.executions == 1
    store.close()


async def test_resuming_a_finished_run_returns_its_result_without_calling_the_model(tmp_path):
    store = EventStore(tmp_path / "agent.db")
    ledger = Ledger()
    first = await make_runner(store, FakeLLM(list(SCRIPT)), ledger).run("go", run_id="run-4")
    again = await make_runner(store, FakeLLM([]), ledger).resume("run-4")
    assert again.status == "completed"
    assert again.final_text == first.final_text
    store.close()


async def test_resume_of_unknown_run_raises(tmp_path):
    store = EventStore(tmp_path / "agent.db")
    with pytest.raises(KeyError):
        await make_runner(store, FakeLLM([]), Ledger()).resume("nope")
    store.close()


def _wait_for_event(db: Path, kind: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if db.exists():
            try:
                conn = sqlite3.connect(db)
                found = conn.execute("SELECT 1 FROM events WHERE kind = ?", (kind,)).fetchone()
                conn.close()
                if found:
                    return
            except sqlite3.OperationalError:
                pass
        time.sleep(0.05)
    raise AssertionError(f"child never wrote a {kind} event")


async def test_real_kill_9_mid_tool_then_resume_in_a_new_process(tmp_path):
    """No simulated crash: a child process is SIGKILLed while its tool is running."""
    db = tmp_path / "agent.db"
    child = subprocess.Popen(
        [sys.executable, "-m", "tests.agent.crash_child", str(db), "run-kill"],
        cwd=BACKEND_DIR,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_for_event(db, "tool_started")
        os.kill(child.pid, signal.SIGKILL)
        child.wait(timeout=10)
    finally:
        if child.poll() is None:
            child.kill()
    assert child.returncode == -signal.SIGKILL

    store = EventStore(db)
    assert store.get_run("run-kill")["status"] == "running"
    ledger = Ledger()
    llm = FakeLLM([text_response("Saved after the restart.")])
    result = await make_runner(store, llm, ledger).resume("run-kill")
    assert result.status == "completed"
    assert result.final_text == "Saved after the restart."
    assert len(llm.calls) == 1
    assert ledger.executions == 1
    store.close()
