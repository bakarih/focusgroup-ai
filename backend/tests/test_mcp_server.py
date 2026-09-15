import pytest

from app.examples import load_hiring_tool_example
from app.mcp_server import get_hiring_tool_example, mcp_server, run_simulation
from app.models.simulation_config import SimulationConfig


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
