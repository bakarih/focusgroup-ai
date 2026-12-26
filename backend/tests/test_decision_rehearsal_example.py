"""The second shipped example: rehearsing an internal decision in front of a review committee."""

import re

import pytest
from fastapi.testclient import TestClient

from app import examples, mcp_server
from app.models.simulation_config import SimulationConfig
from main import app


def load_config() -> SimulationConfig:
    return SimulationConfig.model_validate(examples.load_decision_rehearsal_example())


def test_example_validates_and_meets_the_content_rules():
    config = load_config()

    assert 3 <= len(config.candidates) <= 4
    names = [c.name for c in config.candidates]
    assert len(set(names)) == len(names)
    for name in names:
        # Prompts and the test fake join option names on commas.
        assert "," not in name and ";" not in name
        assert len(name) <= 40

    assert len(config.personas) == 4
    ids = [p.id for p in config.personas]
    assert len(set(ids)) == len(ids)
    for persona in config.personas:
        assert re.fullmatch(r"[a-z]+(_[a-z]+)*", persona.id)
        assert ";" not in persona.name and ":" not in persona.name
        # Personas are joined on ";" in the critic prompt, descriptions included.
        assert ";" not in persona.description and "\n" not in persona.description
        assert persona.weight > 0

    assert config.phase1_turns_per_persona == 1
    assert config.phase3_rounds == 2
    assert config.model_name is None


def test_rest_route_returns_the_shipped_file():
    response = TestClient(app).get("/api/examples/decision-rehearsal")

    assert response.status_code == 200
    assert response.json() == examples.load_decision_rehearsal_example()


@pytest.mark.asyncio
async def test_mcp_tool_returns_the_shipped_file():
    result = await mcp_server.get_decision_rehearsal_example()

    assert result == examples.load_decision_rehearsal_example()


@pytest.mark.asyncio
async def test_mcp_tool_is_listed_and_the_instructions_mention_both_examples():
    names = {tool.name for tool in await mcp_server.mcp_server.list_tools()}

    assert "get_decision_rehearsal_example" in names
    instructions = mcp_server.mcp_server.instructions
    assert "get_hiring_tool_example" in instructions
    assert "get_decision_rehearsal_example" in instructions


@pytest.mark.asyncio
async def test_full_simulation_scores_every_option_with_every_persona():
    config = load_config()

    result = await mcp_server.run_simulation(config)

    scorecard = result["scorecard"]
    assert {e["candidate_name"] for e in scorecard} == {c.name for c in config.candidates}
    for entry in scorecard:
        assert set(entry["persona_ratings"]) == {p.id for p in config.personas}


def test_example_scores_a_decision_not_a_name():
    categories = load_config().scoring_categories

    assert [c.id for c in categories] == ["feasibility", "cost_and_payback", "risk", "speed_of_impact"]
    labels = {c.id: c.label for c in categories}
    assert labels["risk"] == "Risk (10 = low)"  # 10 is the good end here too, and the heading says so
    assert all(c.description.startswith("10 means") for c in categories)


def test_the_naming_example_keeps_the_default_categories():
    assert "scoring_categories" not in examples.load_hiring_tool_example()
