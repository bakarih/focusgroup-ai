"""The v1 critic scores the config's own categories, and refuses an incomplete answer (ADR-0009)."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import mcp_server
from app.graph.nodes.critic import critic_node, render_markdown
from app.models.scorecard_schema import ScorecardCandidateResult, ScorecardResponseSchema
from app.models.simulation_config import SimulationConfig
from app.services.simulation_runner import build_initial_state
from tests.test_websocket_smoke import api, make_tiny_payload, receive_run

CUSTOM = [
    {"id": "cost", "label": "Cost", "description": "10 means cheap {x}."},
    {"id": "risk_2", "label": "Risk (10 = low)", "description": "10 means {low} risk }{."},
]
DEFAULT_IDS = ["scope_coverage", "corporate_safety", "modern_edge", "storytelling_value"]


def scored(name, vectors):
    return ScorecardCandidateResult(candidate_name=name, vectors=vectors, persona_ratings={"p1": 8, "p2": 5})


async def run_critic(monkeypatch, *results, options=("Option A", "Option B")):
    """The critic node on a fixed model answer: what it was asked, and what it emitted."""
    asked, events = [], []

    class Answers:
        def with_structured_output(self, schema):
            return self

        async def ainvoke(self, messages):
            asked.extend(messages)
            return ScorecardResponseSchema(candidates=list(results))

    monkeypatch.setattr("app.graph.nodes.critic.get_chat_model", lambda *a, **k: Answers())
    config = SimulationConfig.model_validate(
        {**make_tiny_payload(), "scoring_categories": CUSTOM, "candidates": [{"name": n} for n in options]}
    )

    async def emit(event):
        events.append(event)

    state = await critic_node(build_initial_state(config), {"configurable": {"emit": emit}})
    return SimpleNamespace(state=state, events=events, prompt="\n".join(m.content for m in asked))


async def test_the_prompt_lists_every_category_and_says_to_key_scores_by_id(monkeypatch):
    run = await run_critic(monkeypatch, *(scored(n, {"cost": 7, "risk_2": 3}) for n in ("Option A", "Option B")))

    assert "- cost: Cost — 10 means cheap {x}." in run.prompt
    assert "- risk_2: Risk (10 = low) — 10 means {low} risk }{." in run.prompt
    assert "keyed by category id" in run.prompt
    assert "scope_coverage" not in run.prompt


async def test_a_complete_answer_drops_invented_categories_and_reports_the_config_list(monkeypatch):
    run = await run_critic(
        monkeypatch,
        scored("Option A", {"cost": 7, "risk_2": 1, "vibes": 10}),
        scored("Option B", {"cost": 10, "risk_2": 3}),
    )

    scorecard = run.state["scorecard"]
    assert [e["vectors"] for e in scorecard] == [{"cost": 7, "risk_2": 1}, {"cost": 10, "risk_2": 3}]
    assert [e["composite_score"] for e in scorecard] == [6.8, 6.8]  # personas only, as before
    ready = run.events[0]
    assert ready["type"] == "scorecard-ready"
    assert ready["scoring_categories"] == CUSTOM
    assert ready["markdown"].splitlines()[:2] == ["| Candidate | cost | risk_2 | Composite |", "|---|---|---|---|"]


async def test_an_option_the_model_invented_does_not_fail_the_run(monkeypatch):
    run = await run_critic(
        monkeypatch,
        *(scored(n, {"cost": 7, "risk_2": 3}) for n in ("Option A", "Option B")),
        scored("Option Z", {"vibes": 99}),
    )

    assert run.state["scorecard"][2]["vectors"] == {}


@pytest.mark.parametrize(
    ("options", "answered"),
    [
        (("Acme ", "Bolt"), ("Acme", "BOLT")),  # tidied by the model
        (("Acme", "ACME"), ("ACME", "Acme")),  # an exact match wins over one that ignores case
    ],
    ids=["spacing and case", "options that differ only by case"],
)
async def test_an_option_is_matched_despite_spacing_and_case_and_keeps_the_configs_name(monkeypatch, options, answered):
    run = await run_critic(
        monkeypatch, *(scored(n, {"cost": i, "risk_2": 3}) for i, n in enumerate(answered, start=1)), options=options
    )

    names = [e["candidate_name"] for e in run.state["scorecard"]]
    assert sorted(names) == sorted(options)
    assert [n.strip().lower() for n in names] == [n.lower() for n in answered]


async def test_an_answer_that_could_mean_two_options_is_not_guessed(monkeypatch):
    with pytest.raises(ValueError, match="no score for option 'ACME'"):
        await run_critic(
            monkeypatch,
            *(scored(n, {"cost": 7, "risk_2": 3}) for n in ("Acme", "acme")),
            options=("Acme", "ACME"),
        )


async def test_every_problem_with_an_answer_is_reported_in_one_error(monkeypatch):
    with pytest.raises(ValueError) as error:
        await run_critic(monkeypatch, scored("Option A", {"cost": 11, "vibes": 5}))

    message = str(error.value)
    assert "no score for option 'Option B'" in message
    assert "'Option A' has no score for category 'risk_2'" in message
    assert "'Option A' scored 11 on category 'cost', outside 1-10" in message


async def test_a_score_of_zero_is_out_of_range(monkeypatch):
    with pytest.raises(ValueError, match="scored 0 on category 'risk_2'"):
        await run_critic(monkeypatch, *(scored(n, {"cost": 1, "risk_2": 0}) for n in ("Option A", "Option B")))


def test_the_markdown_for_the_default_categories_is_unchanged():
    categories = SimulationConfig.model_validate(make_tiny_payload()).model_dump()["scoring_categories"]
    entry = {
        "candidate_name": "Option A",
        "vectors": {"scope_coverage": 7, "corporate_safety": 6, "modern_edge": 8, "storytelling_value": 5},
        "persona_ratings": {},
        "composite_score": 6.8,
    }

    assert render_markdown([entry], categories) == (
        "| Candidate | scope_coverage | corporate_safety | modern_edge | storytelling_value | Composite |\n"
        "|---|---|---|---|---|---|\n"
        "| Option A | 7 | 6 | 8 | 5 | 6.8 |"
    )


def run_over_rest(payload):
    with TestClient(api) as client:
        session_id = client.post("/api/simulations", json=payload).json()["session_id"]
        events = receive_run(client, session_id)
        session = client.get(f"/api/simulations/{session_id}").json()
    return events, session


@pytest.mark.parametrize(
    ("extra", "ids"),
    [({}, DEFAULT_IDS), ({"scoring_categories": CUSTOM}, ["cost", "risk_2"])],
    ids=["default (existing shapes hold)", "custom"],
)
def test_a_run_over_rest_and_websocket_scores_the_configs_categories(extra, ids):
    events, session = run_over_rest({**make_tiny_payload(), **extra})

    ready = next(e for e in events if e["type"] == "scorecard-ready")
    assert set(ready) == {"type", "scorecard", "markdown", "scoring_categories"}
    assert [c["id"] for c in ready["scoring_categories"]] == ids
    assert all(set(c) == {"id", "label", "description"} for c in ready["scoring_categories"])
    assert ready["markdown"].splitlines()[0] == "| Candidate | " + " | ".join(ids) + " | Composite |"
    for entry in ready["scorecard"]:
        assert set(entry) == {"candidate_name", "vectors", "persona_ratings", "composite_score"}
        assert list(entry["vectors"]) == ids
    assert session["state"]["scorecard"] == ready["scorecard"]
    assert events[-1] == {"type": "done"}


def test_an_incomplete_answer_ends_the_run_in_the_usual_error_event(monkeypatch):
    class Forgetful:
        def with_structured_output(self, schema):
            return self

        async def ainvoke(self, messages):
            return ScorecardResponseSchema(candidates=[])

    monkeypatch.setattr("app.graph.nodes.critic.get_chat_model", lambda *a, **k: Forgetful())

    events, session = run_over_rest(make_tiny_payload())

    assert events[-1]["type"] == "error"
    assert "no score for option 'Option A'" in events[-1]["message"]
    assert session["status"] == "error"


@pytest.mark.parametrize(("extra", "ids"), [({}, DEFAULT_IDS), ({"scoring_categories": CUSTOM}, ["cost", "risk_2"])])
async def test_the_mcp_tool_scores_the_configs_categories(extra, ids):
    result = await mcp_server.run_simulation(SimulationConfig.model_validate({**make_tiny_payload(), **extra}))

    assert set(result) == {"scorecard", "markdown", "turns"}
    assert all(list(e["vectors"]) == ids for e in result["scorecard"])
    assert result["markdown"].splitlines()[0] == "| Candidate | " + " | ".join(ids) + " | Composite |"
