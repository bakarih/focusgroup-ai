"""Test doubles for the hand-rolled agent loop. No network, no API key.

FakeLLM plays back a script. Each script entry is an LLMResponse, an
exception to raise, or a callable(messages) -> LLMResponse for responses that
depend on what the loop sent.
"""

import copy
from collections.abc import Callable
from typing import Any

from app.agent.llm import LLMResponse


def text_response(text: str, *, input_tokens: int = 100, output_tokens: int = 20) -> LLMResponse:
    return LLMResponse(
        content=[{"type": "text", "text": text}],
        stop_reason="end_turn",
        usage={"input_tokens": input_tokens, "output_tokens": output_tokens},
    )


def tool_use_response(
    calls: list[tuple[str, str, dict]],
    *,
    text: str | None = None,
    input_tokens: int = 100,
    output_tokens: int = 30,
) -> LLMResponse:
    """calls: (tool_use_id, tool_name, input) for each tool_use block."""
    content: list[dict] = []
    if text:
        content.append({"type": "text", "text": text})
    for tool_use_id, name, tool_input in calls:
        content.append({"type": "tool_use", "id": tool_use_id, "name": name, "input": tool_input})
    return LLMResponse(
        content=content,
        stop_reason="tool_use",
        usage={"input_tokens": input_tokens, "output_tokens": output_tokens},
    )


def stop_response(stop_reason: str, *, text: str = "", stop_details: dict | None = None) -> LLMResponse:
    content = [{"type": "text", "text": text}] if text else []
    return LLMResponse(
        content=content,
        stop_reason=stop_reason,
        usage={"input_tokens": 50, "output_tokens": 10},
        stop_details=stop_details,
    )


ScriptEntry = LLMResponse | BaseException | Callable[[list[dict]], LLMResponse]


class FakeLLM:
    def __init__(self, script: list[ScriptEntry]):
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    async def create(self, *, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse:
        self.calls.append(
            {"system": system, "messages": copy.deepcopy(messages), "tools": copy.deepcopy(tools)}
        )
        if not self.script:
            raise AssertionError("FakeLLM script exhausted: the loop made more calls than expected")
        entry = self.script.pop(0)
        if isinstance(entry, BaseException):
            raise entry
        if callable(entry):
            return entry(messages)
        return entry


class ProcessCrash(BaseException):
    """Simulates the process dying. BaseException so no `except Exception` swallows it."""
