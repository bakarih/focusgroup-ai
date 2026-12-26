"""Critic tracing (ADR-0007): the Moderator-side span around the A2A call, against a
fake LangSmith client and the in-process Critic, and a Critic whose setup fails."""

import logging
from unittest.mock import MagicMock

import langsmith
from langsmith import tracing_context

from app.critic.tracing import critic_instrumentation
from app.tracing import TracingStatus
from tests.critic.helpers import correct_model, running_critic
from tests.critic.test_a2a_roundtrip import TOKEN, _app, _client, _request


async def test_scoring_is_one_span_with_a_summary_of_the_request_and_the_scorecard():
    ls = MagicMock(spec=langsmith.Client)
    async with running_critic(_app(correct_model())) as http:
        with tracing_context(enabled=True, client=ls, project_name="test"):
            scorecard = await _client(http).score(_request())

    spans = [call.kwargs for call in ls.create_run.call_args_list]
    span = next(s for s in spans if s["name"] == "critic.score (A2A)")
    assert span["run_type"] == "chain"
    assert span["inputs"] == {
        "candidates": ["Option A", "Option B"],
        "persona_ids": ["p1", "p2"],
        "category_ids": ["scope_coverage", "corporate_safety", "modern_edge", "storytelling_value"],
        "transcript_turns": 1,
    }
    done = {call.kwargs["run_id"]: call.kwargs for call in ls.update_run.call_args_list}
    assert done[span["id"]]["outputs"] == scorecard.model_dump(mode="json")
    assert TOKEN not in repr(ls.mock_calls)  # the bearer token never reaches a trace


async def test_scoring_emits_nothing_when_tracing_is_off():
    ls = MagicMock(spec=langsmith.Client)
    async with running_critic(_app(correct_model())) as http:
        with tracing_context(client=ls):
            await _client(http).score(_request())
    assert ls.create_run.call_count == 0


def test_a_failed_tracing_setup_leaves_the_critic_untraced(caplog):
    def broken_processor(exporter):
        raise RuntimeError("exporter refused")

    with caplog.at_level(logging.WARNING):
        settings = critic_instrumentation(
            TracingStatus(True, "test-project", "on"),
            environ={"LANGSMITH_API_KEY": "lsv2_not_a_real_key"},
            span_processor=broken_processor,
        )
    assert settings is None
    assert "tracing setup failed" in caplog.text and "exporter refused" in caplog.text
