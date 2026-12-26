from typing import cast

from langchain_core.runnables import RunnableConfig

from app.graph.formatting import (
    format_candidates_list,
    format_categories_list,
    format_personas_list,
    format_turns,
)
from app.graph.llm import get_chat_model
from app.graph.prompts import CRITIC_PROMPT
from app.models.scorecard_schema import ScorecardResponseSchema
from app.models.state import ScorecardEntry, SimulationState


def render_markdown(scorecard: list[ScorecardEntry], categories: list[dict]) -> str:
    keys = [c["id"] for c in categories]
    header = "| Candidate | " + " | ".join(keys) + " | Composite |"
    sep = "|---" * (len(keys) + 2) + "|"
    rows = []
    for entry in sorted(scorecard, key=lambda e: e["composite_score"], reverse=True):
        vectors = " | ".join(str(entry["vectors"].get(k, "")) for k in keys)
        rows.append(f"| {entry['candidate_name']} | {vectors} | {entry['composite_score']} |")
    return "\n".join([header, sep, *rows])


def config_name(answered: str, options: list[str]) -> str:
    """The option the model meant: it may tidy a name's spacing or case. Unchanged if none or several fit."""
    if answered in options:
        return answered
    fits = [name for name in options if name.strip().casefold() == answered.strip().casefold()]
    return fits[0] if len(fits) == 1 else answered


def scoring_problems(result: ScorecardResponseSchema, options: list[str], category_ids: list[str]) -> list[str]:
    """What's missing or out of range: every option needs a 1-10 score for every category."""
    scored = [entry.candidate_name for entry in result.candidates]
    problems = [f"no score for option {name!r}" for name in options if name not in scored]
    for entry in result.candidates:
        if entry.candidate_name not in options:
            continue
        for category_id in category_ids:
            score = entry.vectors.get(category_id)
            if score is None:
                problems.append(f"{entry.candidate_name!r} has no score for category {category_id!r}")
            elif not 1 <= score <= 10:
                problems.append(
                    f"{entry.candidate_name!r} scored {score} on category {category_id!r}, outside 1-10"
                )
    return problems


async def critic_node(state: SimulationState, config: RunnableConfig) -> SimulationState:
    emit = config["configurable"]["emit"]
    cfg = state["config"]
    categories = cfg["scoring_categories"]
    category_ids = [c["id"] for c in categories]

    structured_model = get_chat_model(cfg.get("model_name")).with_structured_output(
        ScorecardResponseSchema
    )
    response = await structured_model.ainvoke(
        CRITIC_PROMPT.format_messages(
            company_context=cfg["company_context"],
            candidates_list=format_candidates_list(cfg["candidates"]),
            personas_list=format_personas_list(cfg["personas"]),
            categories_list=format_categories_list(categories),
            transcript_text=format_turns(state["turns"]),
        )
    )

    result = cast(ScorecardResponseSchema, response)  # what with_structured_output(schema) returns

    options = [c["name"] for c in cfg["candidates"]]
    for entry in result.candidates:
        entry.candidate_name = config_name(entry.candidate_name, options)
    problems = scoring_problems(result, options, category_ids)
    if problems:
        raise ValueError("the critic's scorecard is incomplete: " + "; ".join(problems))

    scorecard: list[ScorecardEntry] = []
    for entry in result.candidates:
        composite = sum(
            entry.persona_ratings.get(p["id"], 0) * p["normalized_weight"] for p in cfg["personas"]
        )
        scorecard.append(
            {
                "candidate_name": entry.candidate_name,
                # categories the model invented are dropped
                "vectors": {k: entry.vectors[k] for k in category_ids if k in entry.vectors},
                "persona_ratings": entry.persona_ratings,
                "composite_score": round(composite, 2),
            }
        )

    state["scorecard"] = scorecard
    state["status"] = "done"
    await emit({
        "type": "scorecard-ready",
        "scorecard": scorecard,
        "markdown": render_markdown(scorecard, categories),
        "scoring_categories": categories,
    })
    await emit({"type": "done"})
    return state
