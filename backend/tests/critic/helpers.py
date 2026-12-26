"""Zero-cost Critic models: Pydantic AI FunctionModels that answer through the
agent's output tool, the same way a real model returns structured output."""

import asyncio
from contextlib import asynccontextmanager

import httpx
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.critic.scorecard import CritiqueRequest
from app.models.simulation_config import DEFAULT_SCORING_CATEGORIES

CATEGORIES = [c.model_dump() for c in DEFAULT_SCORING_CATEGORIES]
CATEGORY_IDS = [c["id"] for c in CATEGORIES]


def scorecard_args(names, persona_ids, rating=7, category_ids=CATEGORY_IDS):
    return {
        "summary": "Scored from the transcript.",
        "candidates": [
            {
                "candidate_name": name,
                "vectors": [{"category_id": cid, "score": 7 - (i % 2)} for i, cid in enumerate(category_ids)],
                "persona_ratings": [{"persona_id": pid, "rating": rating + (i % 2)} for i, pid in enumerate(persona_ids)],
                "rationale": f"{name} was argued for in the verdict phase.",
            }
            for name in names
        ],
    }


def _request_from(messages) -> CritiqueRequest:
    for message in messages:
        for part in getattr(message, "parts", []):
            content = getattr(part, "content", None)
            if isinstance(content, str):
                req = CritiqueRequest.from_prompt(content)
                if req is not None:
                    return req
    raise AssertionError("no critique request in the messages")


def _answer(req: CritiqueRequest, names: list[str] | None = None) -> dict:
    """A scorecard for exactly what the request asks about."""
    category_ids = [c.id for c in req.scoring_categories]
    return scorecard_args(names or req.candidates, req.persona_ids, category_ids=category_ids)


def correct_model(calls: list | None = None) -> FunctionModel:
    """Always returns a scorecard that matches the request."""

    def fn(messages, info: AgentInfo) -> ModelResponse:
        if calls is not None:
            calls.append(len(messages))
        req = _request_from(messages)
        args = _answer(req)
        return ModelResponse(parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)])

    return FunctionModel(fn)


def wrong_then_right_model(calls: list) -> FunctionModel:
    """First answer scores a candidate that doesn't exist; the validator makes it retry."""

    def fn(messages, info: AgentInfo) -> ModelResponse:
        calls.append(len(messages))
        req = _request_from(messages)
        names = ["Made-up Option"] if len(calls) == 1 else req.candidates
        args = _answer(req, names)
        return ModelResponse(parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)])

    return FunctionModel(fn)


def failing_then_correct_model(calls: list) -> FunctionModel:
    def fn(messages, info: AgentInfo) -> ModelResponse:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("model backend fell over")
        req = _request_from(messages)
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=_answer(req))]
        )

    return FunctionModel(fn)


def slow_model(seconds: float) -> FunctionModel:
    async def fn(messages, info: AgentInfo) -> ModelResponse:
        await asyncio.sleep(seconds)
        req = _request_from(messages)
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=_answer(req))]
        )

    return FunctionModel(fn)


@asynccontextmanager
async def running_critic(app):
    """Run the A2A app's lifespan (task manager + worker) and give back an in-process HTTP client."""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://critic") as client:
            yield client
