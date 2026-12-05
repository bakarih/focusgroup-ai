import pytest
from claude_agent_sdk import AgentDefinition, ClaudeAgentOptions, HookMatcher

from app.agent.store import EventStore
from app.models.simulation_config import SimulationConfig
from app.sdk_orchestrator.options import (
    DISALLOWED_TOOLS,
    LOCAL_SERVER,
    MAIN_ALLOWED_TOOLS,
    REMOTE_SERVER,
    build_options,
    persona_agents,
)


@pytest.fixture
def store(tmp_path):
    s = EventStore(tmp_path / "a.db")
    yield s
    s.close()


def _config():
    return SimulationConfig(
        company_context="Test Co",
        framework_description="names",
        candidates=[{"name": "Option A"}, {"name": "Option B"}],
        personas=[
            {"id": "cfo", "name": "The CFO", "description": "cost first", "weight": 60},
            {"id": "eng", "name": "The Engineer", "description": "craft first", "weight": 40},
        ],
    )


def test_persona_subagents_have_no_tools():
    agents = persona_agents(_config().personas)
    assert set(agents) == {"persona-cfo", "persona-eng"}
    for definition in agents.values():
        assert isinstance(definition, AgentDefinition)
        assert definition.tools == []
    assert "cost first" in agents["persona-cfo"].prompt


def test_options_wire_both_mcp_servers_and_least_privilege(store):
    run_id = store.create_run("g", agent="sdk")
    options = build_options(store=store, run_id=run_id, personas=_config().personas, mcp_url="http://127.0.0.1:8000/mcp")
    assert isinstance(options, ClaudeAgentOptions)
    assert options.mcp_servers[REMOTE_SERVER] == {"type": "http", "url": "http://127.0.0.1:8000/mcp"}
    assert options.mcp_servers[LOCAL_SERVER]["type"] == "sdk"
    assert options.allowed_tools == MAIN_ALLOWED_TOOLS
    assert "mcp__focusgroup__run_simulation" in options.disallowed_tools
    assert options.disallowed_tools == DISALLOWED_TOOLS
    assert options.tools == ["Agent"]  # every other built-in (Bash, Write, ...) is off
    assert options.setting_sources == []  # no user or project settings leak in
    assert set(options.agents) == {"persona-cfo", "persona-eng"}
    matcher = options.hooks["PreToolUse"][0]
    assert isinstance(matcher, HookMatcher)
    assert matcher.matcher is None  # every tool call goes through the hook


def test_options_carry_resume_and_budgets(store):
    run_id = store.create_run("g", agent="sdk")
    options = build_options(store=store, run_id=run_id, personas=[], resume="sess-123", max_turns=7, max_budget_usd=0.5)
    assert options.resume == "sess-123"
    assert options.max_turns == 7
    assert options.max_budget_usd == 0.5


def test_allowed_tools_use_the_mcp_naming_convention():
    for name in MAIN_ALLOWED_TOOLS:
        assert name == "Agent" or name.startswith(f"mcp__{LOCAL_SERVER}__") or name.startswith(f"mcp__{REMOTE_SERVER}__")
