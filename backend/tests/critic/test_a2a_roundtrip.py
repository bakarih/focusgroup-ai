"""The Critic over A2A, end to end in one process: real fasta2a server, real
JSON-RPC over an in-process HTTP transport, fake (FunctionModel) model."""

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from app.critic.agent import build_critic_agent
from app.critic.client import (
    CriticAuthError,
    CriticClient,
    CriticDiscoveryError,
    CriticTimeout,
    InvalidScorecard,
    parse_scorecard_artifact,
)
from app.critic.scorecard import CritiqueRequest, Scorecard
from app.critic.server import SKILL_ID, create_app
from app.models.simulation_config import ScoringCategory
from tests.critic.helpers import (
    CATEGORIES,
    correct_model,
    failing_then_correct_model,
    running_critic,
    scorecard_args,
    slow_model,
)

TOKEN = "test-token"


def _request():
    return CritiqueRequest(
        company_context="Test Co",
        candidates=["Option A", "Option B"],
        scoring_categories=CATEGORIES,
        personas=[{"id": "p1", "name": "One", "description": "d"}, {"id": "p2", "name": "Two", "description": "d"}],
        transcript=[{"persona_name": "One", "phase_index": 2, "candidate_name": None, "content": "A wins."}],
    )


def _app(model):
    return create_app(agent=build_critic_agent(model=model), token=TOKEN, url="http://critic")


def _client(http, **kwargs):
    kwargs.setdefault("poll_interval_s", 0.01)
    kwargs.setdefault("retry_base_delay_s", 0.0)
    return CriticClient("http://critic", TOKEN, http_client=http, **kwargs)


def test_server_refuses_to_start_without_a_token():
    with pytest.raises(RuntimeError, match="CRITIC_A2A_TOKEN"):
        create_app(agent=build_critic_agent(model=correct_model()), token="")


async def test_agent_card_is_public_and_advertises_the_skill_and_auth():
    async with running_critic(_app(correct_model())) as http:
        response = await http.get("/.well-known/agent-card.json")
        assert response.status_code == 200
        card = response.json()
        assert [s["id"] for s in card["skills"]] == [SKILL_ID]
        assert card["version"] == "2.0.0"
        assert "bearer" in card["securitySchemes"]


async def test_json_rpc_without_a_token_is_rejected():
    async with running_critic(_app(correct_model())) as http:
        response = await http.post("/", json={"jsonrpc": "2.0", "id": 1, "method": "tasks/get", "params": {"id": "x"}})
        assert response.status_code == 401


async def test_discover_then_score_returns_a_validated_scorecard():
    async with running_critic(_app(correct_model())) as http:
        client = _client(http)
        card = await client.discover()
        assert card["name"] == "FocusGroup Critic"
        scorecard = await client.score(_request())
        assert isinstance(scorecard, Scorecard)
        assert {c.candidate_name for c in scorecard.candidates} == {"Option A", "Option B"}


async def test_wrong_token_fails_fast_without_retrying():
    calls = []
    async with running_critic(_app(failing_then_correct_model(calls))) as http:
        client = CriticClient("http://critic", "wrong", http_client=http, poll_interval_s=0.01, retry_base_delay_s=0)
        with pytest.raises(CriticAuthError):
            await client.score(_request())
    assert calls == []


async def test_a_failed_task_is_retried_as_a_new_task():
    calls = []
    async with running_critic(_app(failing_then_correct_model(calls))) as http:
        scorecard = await _client(http, max_attempts=3).score(_request())
    assert len(calls) == 2
    assert len(scorecard.candidates) == 2


async def test_a_task_that_runs_past_the_deadline_times_out():
    async with running_critic(_app(slow_model(5.0))) as http:
        client = _client(http, timeout_s=0.1, max_attempts=1)
        with pytest.raises(CriticTimeout):
            await client.score(_request())


async def test_discovery_fails_when_the_card_lacks_the_skill():
    app = _app(correct_model())
    app.skills = []
    app._agent_card_json_schema = None
    async with running_critic(app) as http:
        with pytest.raises(CriticDiscoveryError):
            await _client(http).discover()


# --- the client re-validates; it never trusts the remote agent ---------------


def _task_with(data):
    return {"id": "t", "status": {"state": "completed"}, "artifacts": [{"artifact_id": "a", "parts": [{"data": {"result": data}}]}]}


def test_parse_accepts_a_matching_artifact():
    sc = parse_scorecard_artifact(_task_with(scorecard_args(["Option A", "Option B"], ["p1", "p2"])), _request())
    assert len(sc.candidates) == 2


def test_parse_rejects_a_scorecard_for_the_wrong_candidates():
    with pytest.raises(InvalidScorecard):
        parse_scorecard_artifact(_task_with(scorecard_args(["Option Z"], ["p1", "p2"])), _request())


def test_parse_rejects_out_of_range_scores():
    with pytest.raises(InvalidScorecard):
        parse_scorecard_artifact(_task_with(scorecard_args(["Option A", "Option B"], ["p1", "p2"], rating=40)), _request())


def test_parse_rejects_a_scorecard_that_skips_a_category():
    data = scorecard_args(["Option A", "Option B"], ["p1", "p2"], category_ids=["scope_coverage"])
    with pytest.raises(InvalidScorecard, match="corporate_safety"):
        parse_scorecard_artifact(_task_with(data), _request())


async def test_a_custom_category_set_survives_the_round_trip():
    own = [{"id": "cost", "label": "Cost", "description": "10 means cheap."},
           {"id": "risk_2", "label": "Risk", "description": "10 means {low} risk."}]
    seen = []
    request = _request().model_copy(update={"scoring_categories": [ScoringCategory(**c) for c in own]})

    def model(messages, info):
        seen.append((info.instructions, str(messages[-1].parts[-1].content)))
        args = scorecard_args(request.candidates, request.persona_ids, category_ids=["cost", "risk_2"])
        return ModelResponse(parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)])

    async with running_critic(_app(FunctionModel(model))) as http:
        scorecard = await _client(http).score(request)

    assert [[v.category_id for v in c.vectors] for c in scorecard.candidates] == [["cost", "risk_2"]] * 2
    instructions, prompt = seen[-1]
    assert "every category in the request's scoring_categories" in instructions
    assert "description" in instructions and "scope_coverage" not in instructions
    assert "10 means {low} risk." in prompt


def test_parse_rejects_a_task_with_no_artifact():
    with pytest.raises(InvalidScorecard):
        parse_scorecard_artifact({"id": "t", "status": {"state": "completed"}}, _request())
