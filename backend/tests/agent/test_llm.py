"""AnthropicLLM through the real Anthropic SDK, against a mock HTTP transport:
checks the request we send and how we parse the response, with no network."""

import json

import anthropic
import httpx2 as httpx  # the Anthropic SDK 2.x is built on httpx2

from app.agent.llm import FALLBACK_BETA, AnthropicLLM, is_retryable_api_error

CANNED = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-opus-5-5",
    "content": [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "text", "text": "Running it."},
        {"type": "tool_use", "id": "tu_1", "name": "run_focus_group", "input": {"x": 1}},
    ],
    "stop_reason": "tool_use",
    "stop_sequence": None,
    "usage": {"input_tokens": 120, "output_tokens": 40},
}


def make_llm(captured: list, status=200, body=CANNED):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(status, json=body)

    client = anthropic.AsyncAnthropic(
        api_key="test-key", max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    return AnthropicLLM(model="claude-opus-5-5", effort="medium", client=client)


async def test_request_shape_has_effort_fallbacks_and_tools():
    captured = []
    llm = make_llm(captured)
    tools = [{"name": "t", "description": "d", "input_schema": {"type": "object", "properties": {}}, "strict": True}]
    await llm.create(system="sys", messages=[{"role": "user", "content": "hi"}], tools=tools)

    request = captured[0]
    body = json.loads(request.content)
    assert body["model"] == "claude-opus-5-5"
    assert body["output_config"] == {"effort": "medium"}
    assert body["fallbacks"] == "default"
    assert body["tools"][0]["strict"] is True
    assert "thinking" not in body  # Opus 5.5 runs adaptive thinking by default; disabling it is a 400
    assert "tool_choice" not in body  # forced tool_choice is a 400 on Opus 5.5
    assert FALLBACK_BETA in request.headers["anthropic-beta"]


async def test_response_blocks_are_kept_as_json_dicts_for_replay():
    llm = make_llm([])
    response = await llm.create(system="s", messages=[{"role": "user", "content": "hi"}], tools=[])
    assert response.stop_reason == "tool_use"
    assert [b["type"] for b in response.content] == ["thinking", "text", "tool_use"]
    assert response.content[0]["signature"] == "sig"
    assert response.tool_uses()[0]["input"] == {"x": 1}
    assert response.usage == {"input_tokens": 120, "output_tokens": 40}
    json.dumps(response.content)  # must be persistable as-is


async def test_overloaded_and_rate_limited_responses_are_retryable():
    for status in (429, 500, 529):
        llm = make_llm([], status=status, body={"type": "error", "error": {"type": "x", "message": "m"}})
        try:
            await llm.create(system="s", messages=[{"role": "user", "content": "hi"}], tools=[])
        except anthropic.APIStatusError as exc:
            assert is_retryable_api_error(exc), status
        else:
            raise AssertionError("expected an error")


async def test_bad_requests_are_not_retryable():
    llm = make_llm([], status=400, body={"type": "error", "error": {"type": "invalid_request_error", "message": "m"}})
    try:
        await llm.create(system="s", messages=[{"role": "user", "content": "hi"}], tools=[])
    except anthropic.APIStatusError as exc:
        assert not is_retryable_api_error(exc)
