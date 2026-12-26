import pytest
from pydantic import ValidationError

from app.critic.scorecard import CritiqueRequest, Scorecard
from app.models.simulation_config import ScoringCategory
from tests.critic.helpers import CATEGORIES, CATEGORY_IDS


def card(names=("Option A", "Option B"), personas=("p1", "p2"), rating=7, categories=CATEGORY_IDS):
    return Scorecard.model_validate(
        {
            "summary": "A edges B.",
            "candidates": [
                {
                    "candidate_name": name,
                    "vectors": [{"category_id": c, "score": 7} for c in categories],
                    "persona_ratings": [{"persona_id": p, "rating": rating} for p in personas],
                    "rationale": "because",
                }
                for name in names
            ],
        }
    )


def test_valid_scorecard_parses():
    sc = card()
    assert [c.candidate_name for c in sc.candidates] == ["Option A", "Option B"]


@pytest.mark.parametrize("bad", [0, 11])
def test_ratings_are_bounded_one_to_ten(bad):
    with pytest.raises(ValidationError):
        card(rating=bad)


def test_vector_scores_are_bounded():
    data = card().model_dump()
    data["candidates"][0]["vectors"][2]["score"] = 42
    with pytest.raises(ValidationError):
        Scorecard.model_validate(data)


def test_problems_against_catches_missing_and_unexpected_candidates():
    problems = card(names=("Option A", "Option C")).problems_against(["Option A", "Option B"], ["p1", "p2"], CATEGORY_IDS)
    assert any("Option B" in p for p in problems)
    assert any("Option C" in p for p in problems)


def test_problems_against_catches_persona_mismatch():
    problems = card(personas=("p1",)).problems_against(["Option A", "Option B"], ["p1", "p2"], CATEGORY_IDS)
    assert any("p2" in p for p in problems)


def test_problems_against_catches_a_candidate_scored_twice():
    problems = card(names=("Option A", "Option A", "Option B")).problems_against(["Option A", "Option B"], ["p1", "p2"], CATEGORY_IDS)
    assert problems == ["scored the same candidate more than once"]


def test_problems_against_catches_a_rating_from_an_unknown_persona():
    problems = card(names=("Option A",), personas=("p1", "p9")).problems_against(["Option A"], ["p1"], CATEGORY_IDS)
    assert problems == ["'Option A' has ratings from unknown persona(s) ['p9']"]


def test_problems_against_is_empty_for_a_matching_card():
    assert card().problems_against(["Option A", "Option B"], ["p1", "p2"], CATEGORY_IDS) == []


@pytest.mark.parametrize(
    ("categories", "problem"),
    [
        (["cost"], "'Option A' has no score for category(ies) ['risk']"),
        (["cost", "risk", "vibes"], "'Option A' has scores for unknown category(ies) ['vibes']"),
        (["cost", "risk", "cost"], "'Option A' scored category(ies) ['cost'] more than once"),
    ],
    ids=["missing", "unknown", "duplicated"],
)
def test_problems_against_catches_category_mismatch_per_candidate(categories, problem):
    scorecard = card(categories=categories)
    problems = scorecard.problems_against(["Option A", "Option B"], ["p1", "p2"], ["cost", "risk"])
    assert problems == [problem, problem.replace("Option A", "Option B")]


def test_a_request_must_say_what_to_score():
    data = _request().model_dump()
    del data["scoring_categories"]
    with pytest.raises(ValidationError):
        CritiqueRequest.model_validate(data)


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({}, CATEGORY_IDS),  # a run saved by an older version has no categories in its config
        ({"scoring_categories": [{"id": "cost", "label": "Cost", "description": "cheap"}]}, ["cost"]),
    ],
    ids=["saved by an older version", "custom"],
)
def test_from_simulation_takes_the_categories_from_the_stored_config(extra, expected):
    config = {"company_context": "Test Co", "candidates": [{"name": "A"}, {"name": "B"}], "personas": [], **extra}
    req = CritiqueRequest.from_simulation({"config": config, "turns": []}, max_transcript_tokens=3000)
    assert [c.id for c in req.scoring_categories] == expected
    assert all(isinstance(c, ScoringCategory) for c in req.scoring_categories)


def _request():
    return CritiqueRequest(
        company_context="Test Co",
        candidates=["Option A", "Option B"],
        scoring_categories=CATEGORIES,
        personas=[
            {"id": "p1", "name": "One", "description": "d"},
            {"id": "p2", "name": "Two", "description": "d"},
        ],
        transcript=[{"persona_name": "One", "phase_index": 2, "candidate_name": None, "content": "A is better."}],
    )


def test_request_round_trips_through_the_prompt_text():
    req = _request()
    assert CritiqueRequest.from_prompt(req.to_prompt()) == req


def test_from_prompt_returns_none_for_unrelated_text():
    assert CritiqueRequest.from_prompt("hello") is None


@pytest.mark.parametrize("body", ["not json", '{"company_context": "Test Co"}'])
def test_from_prompt_returns_none_for_a_broken_request(body):
    assert CritiqueRequest.from_prompt(f"<critique_request>\n{body}\n</critique_request>") is None


def test_from_simulation_budgets_the_transcript():
    simulation = {
        "config": {
            "company_context": "Test Co",
            "candidates": [{"name": "Option A"}, {"name": "Option B"}],
            "personas": [{"id": "p1", "name": "One", "description": "d", "weight": 1}],
        },
        "turns": [
            {"persona_name": "One", "phase_index": 0, "candidate_name": "Option A", "content": "x" * 4000, "turn_index": i}
            for i in range(20)
        ]
        + [{"persona_name": "One", "phase_index": 2, "candidate_name": None, "content": "verdict", "turn_index": 20}],
    }
    req = CritiqueRequest.from_simulation(simulation, max_transcript_tokens=3000)
    assert req.candidates == ["Option A", "Option B"]
    assert req.persona_ids == ["p1"]
    assert req.transcript[-1]["content"] == "verdict"
    assert len(req.transcript) < 21
