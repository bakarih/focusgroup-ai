"""The single seam between the agent loop and the model (ADR-0001).

The loop only knows LLMClient.create(). AnthropicLLM is the real
implementation; tests use tests/agent/fakes.FakeLLM. Content blocks are kept
as plain JSON dicts so they can be persisted to the event log and sent back
to the API unchanged on the next request (append-only history).
"""

from dataclasses import dataclass, field
from typing import Any, Protocol, cast

import anthropic
from anthropic.types import MessageParam, ToolParam
from langsmith.wrappers import wrap_anthropic

FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class LLMResponse:
    content: list[dict[str, Any]]
    stop_reason: str
    usage: dict[str, int] = field(default_factory=dict)
    stop_details: dict[str, Any] | None = None
    model: str | None = None

    def text(self) -> str:
        return "".join(b.get("text", "") for b in self.content if b.get("type") == "text")

    def tool_uses(self) -> list[dict[str, Any]]:
        return [b for b in self.content if b.get("type") == "tool_use"]


class LLMClient(Protocol):
    async def create(self, *, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse: ...


def is_retryable_api_error(exc: BaseException) -> bool:
    """429, 5xx (including 529 overloaded), timeouts, and connection errors are transient.
    Every other 4xx means the request itself is wrong; retrying won't help."""
    if isinstance(exc, (anthropic.RateLimitError, anthropic.APIConnectionError)):
        return True
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code >= 500
    return False


class AnthropicLLM:
    """Claude via the Messages API.

    Opus 5.5 runs adaptive thinking by default (it can't be turned off), so
    effort is the depth control. Refusal fallbacks are on by default: if a
    safety classifier declines, the API re-runs the request on a fallback
    model inside the same call.
    """

    def __init__(
        self,
        *,
        model: str,
        effort: str = "medium",
        max_tokens: int = 16000,
        use_fallbacks: bool = True,
        api_key: str | None = None,
        client: anthropic.AsyncAnthropic | None = None,
    ):
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.use_fallbacks = use_fallbacks
        # max_retries=0: retries belong to app.agent.retry, one policy in one place.
        # api_key=None lets the SDK resolve credentials itself (env vars, then an `ant auth login` profile).
        client = client or (
            anthropic.AsyncAnthropic(api_key=api_key, max_retries=0)
            if api_key
            else anthropic.AsyncAnthropic(max_retries=0)
        )
        # Each model call becomes a LangSmith span when tracing is on (ADR-0007); a pass-through when it's off.
        self._client = wrap_anthropic(client)

    def _request(self, system: str, messages: list[dict], tools: list[dict]) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": messages,
            "tools": tools,
            "output_config": {"effort": self.effort},
        }
        if self.use_fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    async def create(self, *, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse:
        response = await self._client.beta.messages.create(**self._request(system, messages, tools))
        stop_details = getattr(response, "stop_details", None)
        return LLMResponse(
            content=[block.model_dump(mode="json", exclude_none=True) for block in response.content],
            stop_reason=response.stop_reason or "",
            usage={
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
            },
            stop_details=stop_details.model_dump(mode="json") if stop_details is not None else None,
            model=response.model,
        )

    async def count_tokens(self, *, system: str, messages: list[dict], tools: list[dict]) -> int:
        """Exact request size, for calibrating context.estimate_tokens in a paid smoke run."""
        result = await self._client.messages.count_tokens(
            model=self.model,
            system=system,
            messages=cast("list[MessageParam]", messages),
            tools=cast("list[ToolParam]", tools),
        )
        return result.input_tokens
