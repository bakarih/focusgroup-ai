"""Exposes the simulation engine as an MCP tool.

Reuses the exact same graph (app.graph.build_graph) that the REST+WebSocket
API drives — this module only decides what to do with emitted events (report
MCP progress instead of streaming over a WebSocket) and blocks until the run
finishes, since a single MCP tool call is a request/response, not a stream.
For a live, token-by-token view of a run, use the REST+WebSocket API instead
(POST /api/simulations, then WS /ws/simulations/{session_id}).
"""

from mcp.server.mcpserver import Context, MCPServer

from app.examples import load_decision_rehearsal_example, load_hiring_tool_example
from app.graph.nodes.critic import render_markdown
from app.models.simulation_config import SimulationConfig
from app.services.simulation_runner import build_initial_state, run_to_completion

mcp_server = MCPServer(
    name="FocusGroup.AI",
    instructions=(
        "Runs a stateful multi-persona focus-group debate (Planner -> Executor -> "
        "Critic) over up to 5 options and up to 5 personas, and returns a weighted "
        "scorecard. For a ready-to-run example config, call get_hiring_tool_example "
        "(brand names) or get_decision_rehearsal_example (an internal decision "
        "rehearsed in front of a review committee)."
    ),
)


@mcp_server.tool()
async def run_simulation(config: SimulationConfig, ctx: Context | None = None) -> dict:
    """Run a full focus-group simulation to completion and return its scorecard.

    Blocks until all three phases finish and the critic has scored every
    option — this can take anywhere from several seconds to a couple of
    minutes depending on model and config size. Progress is reported via MCP
    progress notifications as each phase starts and completes.
    """
    total_phases = 3
    phases_done = 0

    async def emit(event: dict) -> None:
        nonlocal phases_done
        if ctx is None:
            return
        if event["type"] == "phase-start":
            await ctx.report_progress(phases_done, total_phases, f"Starting: {event['phase_name']}")
        elif event["type"] == "phase-complete":
            phases_done += 1
            await ctx.report_progress(phases_done, total_phases)
        elif event["type"] == "persona-turn-complete":
            preview = event["content"][:140]
            await ctx.info(f"{event['persona_name']}: {preview}")
        elif event["type"] == "error":
            await ctx.error(event["message"])

    final_state = await run_to_completion(build_initial_state(config), emit)

    if final_state["status"] == "error":
        raise RuntimeError(final_state["error"] or "simulation failed")

    scorecard = final_state["scorecard"] or []
    return {
        "scorecard": scorecard,
        "markdown": render_markdown(scorecard, final_state["config"]["scoring_categories"]),
        "turns": final_state["turns"],
    }


@mcp_server.tool()
async def get_hiring_tool_example() -> dict:
    """Return the shipped Spectrum Hire example SimulationConfig, ready to pass to run_simulation."""
    return load_hiring_tool_example()


@mcp_server.tool()
async def get_decision_rehearsal_example() -> dict:
    """Return the shipped decision-rehearsal SimulationConfig, ready to pass to run_simulation.

    Committee roles debate options for handling a support backlog. It surfaces
    likely objections to prepare for, not a prediction of what real people will decide.
    """
    return load_decision_rehearsal_example()
