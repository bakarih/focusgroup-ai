"""In-process MCP tools for the SDK orchestrator (create_sdk_mcp_server).

Every @tool here is a thin adapter over the same ToolRegistry the hand-rolled
loop uses, so validation, confirmation, timeouts, untrusted-output wrapping,
and the audit log are identical in both harnesses.

The SDK version runs the debate itself: persona subagents speak, and the
orchestrator records their turns with start_panel / record_turn. Those turns
land in the same artifact shape run_focus_group writes, so request_critique
sends them to the Critic over A2A unchanged.
"""

import hashlib
from pathlib import Path
from typing import Any, cast

from claude_agent_sdk import SdkMcpTool, create_sdk_mcp_server, tool
from pydantic import Field, ValidationError

from app.agent.moderator_tools import (
    CategorizedInput,
    ComputeCompositeInput,
    Critic,
    RequestCritiqueInput,
    SaveRecommendationInput,
    compute_composite,
    config_problems,
    make_request_critique,
    make_save_recommendation,
)
from app.agent.tools import (
    ConfirmFn,
    ToolContext,
    ToolError,
    ToolInput,
    ToolRegistry,
    ToolSpec,
    deny_all,
    tool_schema,
)
from app.config import settings
from app.models.simulation_config import SimulationConfig

LOCAL_SERVER = "local"


class PersonaIn(ToolInput):
    id: str
    name: str
    description: str
    weight: float = Field(gt=0)


class StartPanelInput(CategorizedInput):
    company_context: str
    framework_description: str
    candidates: list[str]
    personas: list[PersonaIn]


class RecordTurnInput(ToolInput):
    simulation_id: str
    persona_id: str
    phase_index: int = Field(ge=0, le=2, description="0 first impressions, 1 friction and trust, 2 verdict")
    candidate_name: str | None = Field(description="The option discussed, or null for a cross-option verdict")
    content: str = Field(max_length=4000, description="The persona subagent's words, verbatim")


async def start_panel(args: StartPanelInput, ctx: ToolContext) -> dict:
    try:
        config = SimulationConfig(
            company_context=args.company_context,
            framework_description=args.framework_description,
            candidates=[{"name": c} for c in args.candidates],
            personas=[p.model_dump() for p in args.personas],
            **args.category_overrides(),
        )
    except ValidationError as exc:
        raise ToolError(f"invalid panel: {config_problems(exc)}") from exc
    simulation_id = "panel-" + hashlib.sha256(ctx.idempotency_key.encode()).hexdigest()[:12]
    key = f"simulation:{simulation_id}"
    if ctx.store.get_artifact(ctx.run_id, key) is None:
        ctx.store.put_artifact(ctx.run_id, key, {"config": config.model_dump(), "turns": [], "scorecard": None})
    return {
        "simulation_id": simulation_id,
        "subagents": [f"persona-{p.id}" for p in config.personas],
        "next": "Ask each persona subagent for its view, then record_turn with its exact words.",
    }


async def record_turn(args: RecordTurnInput, ctx: ToolContext) -> dict:
    key = f"simulation:{args.simulation_id}"
    panel = ctx.store.get_artifact(ctx.run_id, key)
    if panel is None:
        raise ToolError(f"no panel {args.simulation_id!r}; call start_panel first")
    personas = {p["id"]: p for p in panel["config"]["personas"]}
    if args.persona_id not in personas:
        raise ToolError(f"persona {args.persona_id!r} is not on this panel ({sorted(personas)})")
    candidates = [c["name"] for c in panel["config"]["candidates"]]
    if args.candidate_name is not None and args.candidate_name not in candidates:
        raise ToolError(f"{args.candidate_name!r} is not one of the candidates {candidates}")
    turn_index = len(panel["turns"])
    panel["turns"].append({
        "turn_index": turn_index,
        "persona_id": args.persona_id,
        "persona_name": personas[args.persona_id]["name"],
        "phase_index": args.phase_index,
        "candidate_name": args.candidate_name,
        "content": args.content,
    })
    ctx.store.put_artifact(ctx.run_id, key, panel)
    return {"recorded": True, "turn_index": turn_index}


def build_registry(
    *, critic: Critic | None, reports_dir: Path, confirm: ConfirmFn, audit: Any
) -> ToolRegistry:
    reg = ToolRegistry(audit=audit, confirm=confirm)
    reg.register(ToolSpec("start_panel", "Open a focus-group panel; returns a simulation_id.", StartPanelInput,
                          start_panel, timeout_s=5))
    reg.register(ToolSpec("record_turn", "Record one persona subagent's turn on a panel, verbatim.", RecordTurnInput,
                          record_turn, timeout_s=5))
    reg.register(ToolSpec("compute_composite", "Weighted composite from ratings and weights.", ComputeCompositeInput,
                          compute_composite, timeout_s=5))
    reg.register(ToolSpec(
        "request_critique", "Send a panel's transcript to the Critic agent over A2A for scoring.",
        RequestCritiqueInput, make_request_critique(critic, settings.critic_transcript_tokens),
        timeout_s=settings.critic_timeout_s * 3 + 30, max_output_chars=10_000,
    ))
    reg.register(ToolSpec(
        "save_recommendation", "Save the final recommendation memo (side effect; needs confirmation).",
        SaveRecommendationInput, make_save_recommendation(reports_dir), side_effect=True, timeout_s=10,
    ))
    return reg


def build_local_tools(
    *,
    store: Any,
    run_id: str,
    ledger,
    critic: Critic | None = None,
    reports_dir: str | Path | None = None,
    confirm: ConfirmFn = deny_all,
) -> list[SdkMcpTool]:
    registry = build_registry(
        critic=critic, reports_dir=Path(reports_dir or settings.reports_dir), confirm=confirm, audit=store
    )
    allowlist = registry.names()

    def adapter(name: str) -> SdkMcpTool:
        spec = cast(ToolSpec, registry.get(name))  # name comes from registry.names()

        async def handler(args: dict[str, Any]) -> dict[str, Any]:
            tool_use_id = ledger.take(f"mcp__{LOCAL_SERVER}__{name}", args)
            ctx = ToolContext(run_id=run_id, tool_use_id=tool_use_id, store=store)
            result = await registry.execute(name, args, ctx, allowlist)
            return {"content": [{"type": "text", "text": result.content}], "is_error": result.is_error}

        return tool(name, spec.description, tool_schema(spec.input_model))(handler)

    return [adapter(name) for name in sorted(allowlist)]


def build_local_server(**kwargs):
    return create_sdk_mcp_server(LOCAL_SERVER, version="1.0.0", tools=build_local_tools(**kwargs))
