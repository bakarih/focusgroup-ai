from types import SimpleNamespace

import pytest

from app.examples import load_hiring_tool_example
from app.mcp_server import get_hiring_tool_example, mcp_server, run_simulation
from app.models.simulation_config import SimulationConfig
from app.models.state import PHASE_NAMES


def make_tiny_config() -> SimulationConfig:
    return SimulationConfig(
        company_context="Test Co",
        framework_description="Testing two names with two personas",
        candidates=[{"name": "Option A"}, {"name": "Option B"}],
        personas=[
            {"id": "p1", "name": "Persona One", "description": "d", "weight": 60},
            {"id": "p2", "name": "Persona Two", "description": "d", "weight": 40},
        ],
        phase1_turns_per_persona=1,
        phase3_rounds=1,
    )


@pytest.mark.asyncio
async def test_run_simulation_tool_returns_scorecard_and_transcript():
    # Called directly (no MCP transport, ctx=None) — exercises the same
    # fake-LLM-mocked graph as test_graph_smoke.py, just through the tool
    # wrapper instead of build_graph() directly.
    result = await run_simulation(make_tiny_config())

    assert {entry["candidate_name"] for entry in result["scorecard"]} == {"Option A", "Option B"}
    assert "Option A" in result["markdown"]
    assert len(result["turns"]) > 0


@pytest.mark.asyncio
async def test_get_hiring_tool_example_tool_matches_shipped_file():
    assert await get_hiring_tool_example() == load_hiring_tool_example()


@pytest.mark.asyncio
async def test_tools_are_registered_on_the_mcp_server():
    tools = await mcp_server.list_tools()
    names = {tool.name for tool in tools}
    assert {"run_simulation", "get_hiring_tool_example"} <= names


def test_mcp_endpoint_is_mounted_on_the_app():
    from main import app

    mount_paths = {route.path for route in app.routes if hasattr(route, "path")}
    assert "/mcp" in mount_paths


class RecordingContext:
    """Stands in for the MCP Context: keeps what the client would have been sent, in order."""

    def __init__(self):
        self.sent = []

    async def report_progress(self, progress, total=None, message=None):
        self.sent.append(("progress", progress, total, message))

    async def info(self, data):
        self.sent.append(("info", data))

    async def error(self, data):
        self.sent.append(("error", data))


@pytest.mark.asyncio
async def test_run_simulation_reports_each_phase_and_turn_in_order():
    ctx = RecordingContext()

    await run_simulation(make_tiny_config(), ctx)

    def turns(*speakers):
        return [("info", f"Persona {s}: This is a mock panelist turn. ") for s in speakers]

    # phases 1-2 go candidate by candidate, phase 3 is one round
    speakers = [["One", "Two", "One", "Two"], ["One", "Two", "One", "Two"], ["One", "Two"]]
    expected = []
    for done, (name, who) in enumerate(zip(PHASE_NAMES, speakers, strict=True)):
        expected.append(("progress", done, 3, f"Starting: {name}"))
        expected.extend(turns(*who))
        expected.append(("progress", done + 1, 3, None))
    assert ctx.sent == expected


@pytest.mark.asyncio
async def test_turn_log_messages_are_cut_to_140_characters(monkeypatch):
    class LongWinded:
        def with_config(self, **kwargs):
            return self

        async def astream(self, messages):
            yield SimpleNamespace(content="x" * 500)

    monkeypatch.setattr("app.graph.nodes.executor.get_chat_model", lambda *a, **k: LongWinded())
    ctx = RecordingContext()

    result = await run_simulation(make_tiny_config(), ctx)

    logs = [entry[1] for entry in ctx.sent if entry[0] == "info"]
    assert logs[0] == "Persona One: " + "x" * 140
    assert result["turns"][0]["content"] == "x" * 500


@pytest.mark.asyncio
async def test_run_simulation_raises_when_the_model_fails(monkeypatch):
    def broken_model(*args, **kwargs):
        raise RuntimeError("model backend fell over")

    monkeypatch.setattr("app.graph.nodes.planner.get_chat_model", broken_model)
    with pytest.raises(RuntimeError, match="model backend fell over"):
        await run_simulation(make_tiny_config(), RecordingContext())


# The graph today raises rather than ending in an error state, so these two fake the runner.
@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "message"), [("out of budget", "out of budget"), (None, "simulation failed")])
async def test_run_simulation_raises_when_the_run_ends_in_an_error_state(monkeypatch, error, message):
    async def failed_run(initial_state, emit):
        await emit({"type": "error", "message": message})
        return {**initial_state, "status": "error", "error": error}

    monkeypatch.setattr("app.mcp_server.run_to_completion", failed_run)
    ctx = RecordingContext()

    with pytest.raises(RuntimeError, match=message):
        await run_simulation(make_tiny_config(), ctx)
    assert ctx.sent == [("error", message)]
