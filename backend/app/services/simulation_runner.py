"""Runs a SimulationConfig through the graph to completion.

Shared by both consumers of the graph: session_store's WebSocket-streaming
path and the MCP tool's blocking path. Neither owns this logic — they only
differ in what they do with emitted events (push to a queue/event log vs.
report MCP progress) and in the initial state's session_id.
"""

import uuid

from app.graph.build_graph import build_graph
from app.models.simulation_config import SimulationConfig
from app.models.state import SimulationState


def build_initial_state(config: SimulationConfig, session_id: str | None = None) -> SimulationState:
    return {
        "config": config.model_dump(),
        "session_id": session_id or f"mcp-{uuid.uuid4().hex[:8]}",
        "phases": [],
        "current_phase_index": 0,
        "turns": [],
        "scorecard": None,
        "status": "planning",
        "error": None,
    }


async def run_to_completion(initial_state: SimulationState, emit) -> SimulationState:
    graph = build_graph()
    return await graph.ainvoke(initial_state, config={"configurable": {"emit": emit}})
