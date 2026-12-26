"""Scoring categories on a config (ADR-0009): the field, its limits, and the default four."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.models.simulation_config import DEFAULT_SCORING_CATEGORIES, ScoringCategory, SimulationConfig
from tests.test_websocket_smoke import api, make_tiny_payload

DEFAULT_IDS = ["scope_coverage", "corporate_safety", "modern_edge", "storytelling_value"]


def category(**overrides) -> dict:
    return {"id": "cost", "label": "Cost", "description": "10 means cheap.", **overrides}


def config(**overrides) -> SimulationConfig:
    return SimulationConfig.model_validate({**make_tiny_payload(), **overrides})


def test_a_config_without_categories_gets_the_default_four_in_order():
    categories = config().scoring_categories

    assert [c.id for c in categories] == DEFAULT_IDS
    assert [c.label for c in categories] == [
        "Scope Coverage", "Corporate Safety", "Modern Edge", "Storytelling Value"
    ]
    assert all(c.description for c in categories)


def test_a_config_keeps_its_own_categories():
    own = [category(), category(id="risk_2", label="Risk", description="10 means low risk.")]

    assert config(scoring_categories=own).model_dump()["scoring_categories"] == own


def test_one_config_cannot_change_the_default_another_sees():
    first = config()
    first.scoring_categories.pop()
    with pytest.raises(ValidationError):
        first.scoring_categories[0].label = "Changed"

    assert [c.id for c in config().scoring_categories] == DEFAULT_IDS
    assert [c.label for c in DEFAULT_SCORING_CATEGORIES][0] == "Scope Coverage"


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "Cost"}, {"id": "cost!"}, {"id": "two words"}, {"id": ""}, {"id": "cost\n"},
        {"label": ""}, {"label": "   "}, {"description": ""}, {"description": " \n "},
    ],
)
def test_a_category_needs_a_slug_id_a_label_and_a_description(bad):
    with pytest.raises(ValidationError):
        ScoringCategory.model_validate(category(**bad))


@pytest.mark.parametrize("count", [1, 6])
def test_one_to_six_categories_are_accepted(count):
    own = [category(id=f"c{i}") for i in range(count)]

    assert len(config(scoring_categories=own).scoring_categories) == count


@pytest.mark.parametrize("own", [[], [category(id=f"c{i}") for i in range(7)]], ids=["none", "seven"])
def test_no_categories_or_more_than_six_is_an_error(own):
    with pytest.raises(ValidationError):
        config(scoring_categories=own)


def test_a_duplicate_id_is_named():
    with pytest.raises(ValidationError, match="used more than once: 'cost'"):
        config(scoring_categories=[category(), category(id="risk"), category()])


def test_an_empty_list_is_a_422_over_rest():
    with TestClient(api) as client:
        response = client.post("/api/simulations", json={**make_tiny_payload(), "scoring_categories": []})

    assert response.status_code == 422
