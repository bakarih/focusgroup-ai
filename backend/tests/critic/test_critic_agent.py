from app.critic.agent import build_critic_agent
from app.critic.scorecard import CritiqueRequest, Scorecard
from tests.critic.helpers import correct_model, wrong_then_right_model


def _request():
    return CritiqueRequest(
        company_context="Test Co",
        candidates=["Option A", "Option B"],
        personas=[{"id": "p1", "name": "One", "description": "d"}, {"id": "p2", "name": "Two", "description": "d"}],
        transcript=[{"persona_name": "One", "phase_index": 2, "candidate_name": None, "content": "A wins."}],
    )


async def test_critic_returns_a_typed_scorecard():
    agent = build_critic_agent(model=correct_model())
    result = await agent.run(_request().to_prompt())
    assert isinstance(result.output, Scorecard)
    assert [c.candidate_name for c in result.output.candidates] == ["Option A", "Option B"]


async def test_mismatched_candidates_trigger_a_validation_retry():
    calls = []
    agent = build_critic_agent(model=wrong_then_right_model(calls))
    result = await agent.run(_request().to_prompt())
    assert len(calls) == 2  # the output validator raised ModelRetry once
    assert [c.candidate_name for c in result.output.candidates] == ["Option A", "Option B"]


def test_building_the_default_agent_needs_no_api_key():
    agent = build_critic_agent()
    assert agent.name == "focusgroup-critic"
