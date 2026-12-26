import pytest
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelRequest, ModelResponse, SystemPromptPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from app.critic.agent import build_critic_agent
from app.critic.scorecard import CritiqueRequest, Scorecard
from tests.critic.helpers import CATEGORIES, correct_model, scorecard_args, wrong_then_right_model


def _request():
    return CritiqueRequest(
        company_context="Test Co",
        candidates=["Option A", "Option B"],
        scoring_categories=CATEGORIES,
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


async def test_a_missing_category_triggers_a_validation_retry():
    replies = []

    def fn(messages, info):
        replies.append(str(messages[-1].parts[-1].content))
        ids = ["scope_coverage", "vibes"] if len(replies) == 1 else [c["id"] for c in CATEGORIES]
        args = scorecard_args(["Option A", "Option B"], ["p1", "p2"], category_ids=ids)
        return ModelResponse(parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)])

    result = await build_critic_agent(model=FunctionModel(fn)).run(_request().to_prompt())
    assert len(replies) == 2
    assert "corporate_safety" in replies[1] and "vibes" in replies[1]
    assert [v.category_id for v in result.output.candidates[0].vectors] == [c["id"] for c in CATEGORIES]


async def test_the_request_is_found_in_earlier_messages_when_there_is_no_new_prompt():
    history = [ModelRequest(parts=[UserPromptPart(content="hello"), UserPromptPart(content=_request().to_prompt())])]
    result = await build_critic_agent(model=correct_model()).run(message_history=history)
    assert [c.candidate_name for c in result.output.candidates] == ["Option A", "Option B"]


@pytest.mark.parametrize(
    "history",
    [[], [ModelRequest(parts=[SystemPromptPart(content=_request().to_prompt())])]],
    ids=["no request at all", "request outside a user message"],
)
async def test_without_a_request_from_the_user_the_model_is_told_to_retry_and_the_run_fails(history):
    replies = []  # what the model was sent before each answer

    def fn(messages, info):
        replies.append(str(messages[-1].parts[-1].content))
        args = scorecard_args(["Option A", "Option B"], ["p1", "p2"])
        return ModelResponse(parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)])

    with pytest.raises(UnexpectedModelBehavior):
        await build_critic_agent(model=FunctionModel(fn)).run("Score these please.", message_history=history)
    assert len(replies) == 3  # the first answer and two retries
    assert all("No critique request was found" in r for r in replies[1:])


def test_building_the_default_agent_needs_no_api_key():
    agent = build_critic_agent()
    assert agent.name == "focusgroup-critic"
