import pytest

from app.agent.store import EventStore
from app.sdk_orchestrator.hooks import CallLedger, make_pre_tool_use_hook

ALLOW = {"main": {"mcp__local__compute_composite", "Agent"}}


@pytest.fixture
def store(tmp_path):
    s = EventStore(tmp_path / "a.db")
    yield s
    s.close()


def _input(tool, args=None, agent_type=None):
    data = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": args or {}, "tool_use_id": "tu_1",
            "session_id": "s", "transcript_path": "/tmp/t", "cwd": "/tmp"}
    if agent_type:
        data["agent_type"] = agent_type
        data["agent_id"] = "a1"
    return data


async def test_allowlisted_tool_gets_no_opinion_and_is_audited(store):
    run_id = store.create_run("g", agent="sdk")
    hook = make_pre_tool_use_hook(ALLOW, audit=store, run_id=run_id)
    out = await hook(_input("mcp__local__compute_composite", {"ratings": []}), "tu_1", {"signal": None})
    assert out == {}
    assert store.audit_rows(run_id)[0]["decision"] == "allowed"


async def test_tool_off_the_allowlist_is_denied_with_a_reason(store):
    run_id = store.create_run("g", agent="sdk")
    hook = make_pre_tool_use_hook(ALLOW, audit=store, run_id=run_id)
    out = await hook(_input("Bash", {"command": "rm -rf /"}), "tu_1", {"signal": None})
    decision = out["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    assert "Bash" in decision["permissionDecisionReason"]
    assert store.audit_rows(run_id)[0]["decision"] == "denied"


async def test_subagents_get_their_own_allowlist(store):
    run_id = store.create_run("g", agent="sdk")
    hook = make_pre_tool_use_hook({**ALLOW, "persona": set()}, audit=store, run_id=run_id)
    out = await hook(_input("mcp__local__compute_composite", agent_type="persona-cfo"), "tu_1", {"signal": None})
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


async def test_unknown_subagent_types_fall_back_to_no_tools(store):
    run_id = store.create_run("g", agent="sdk")
    hook = make_pre_tool_use_hook(ALLOW, audit=store, run_id=run_id)
    out = await hook(_input("Agent", agent_type="something-else"), "tu_1", {"signal": None})
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


async def test_hook_notes_the_tool_use_id_for_the_handler(store):
    run_id = store.create_run("g", agent="sdk")
    ledger = CallLedger()
    hook = make_pre_tool_use_hook(ALLOW, audit=store, run_id=run_id, ledger=ledger)
    await hook(_input("mcp__local__compute_composite", {"ratings": [1]}), "tu_77", {"signal": None})
    assert ledger.take("mcp__local__compute_composite", {"ratings": [1]}) == "tu_77"


def test_ledger_falls_back_to_a_stable_digest_id():
    ledger = CallLedger()
    a = ledger.take("mcp__local__x", {"k": 1})
    b = ledger.take("mcp__local__x", {"k": 1})
    assert a == b and a.startswith("sdk-")
