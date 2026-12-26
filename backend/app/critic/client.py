"""The orchestrator's side of the A2A boundary (ADR-0006).

discover → send a task → poll it to a terminal state → parse and re-validate
the artifact. Transient failures (transport errors, timeouts, failed tasks,
invalid scorecards) are retried as new tasks with backoff; auth failures and
rejections fail fast.
"""

import asyncio
import re
import time
import uuid
from collections.abc import Awaitable, Callable

import httpx
from fasta2a.client import A2AClient, UnexpectedResponseError
from langsmith import traceable
from pydantic import ValidationError

from app.agent.retry import retry_async
from app.critic.scorecard import CONTRACT_VERSION, CritiqueRequest, Scorecard
from app.critic.server import CARD_PATH, SKILL_ID


class CriticError(Exception):
    pass


class CriticAuthError(CriticError):
    pass


class CriticDiscoveryError(CriticError):
    pass


class CriticRejected(CriticError):
    pass


class CriticTaskFailed(CriticError):
    pass


class CriticTimeout(CriticError):
    pass


class InvalidScorecard(CriticError):
    pass


RETRYABLE = (CriticTaskFailed, CriticTimeout, InvalidScorecard, httpx.TransportError)


def parse_scorecard_artifact(task: dict, request: CritiqueRequest) -> Scorecard:
    """Find the Scorecard in a completed task's artifacts and validate it against the request."""
    for artifact in task.get("artifacts") or []:
        for part in artifact.get("parts", []):
            data = part.get("data")
            if isinstance(data, dict) and "result" in data:
                try:
                    scorecard = Scorecard.model_validate(data["result"])
                except ValidationError as exc:
                    raise InvalidScorecard(f"artifact does not match the Scorecard schema: {exc}") from exc
                problems = scorecard.problems_against(
                    request.candidates, request.persona_ids, request.category_ids
                )
                if problems:
                    raise InvalidScorecard("; ".join(problems))
                return scorecard
    raise InvalidScorecard("the completed task has no Scorecard artifact")


def _major(version: object) -> str | None:
    """The major part of a MAJOR.MINOR.PATCH version, or None if it isn't one."""
    match = re.fullmatch(r"(\d+)\.\d+\.\d+", version) if isinstance(version, str) else None
    return match.group(1) if match else None


def _trace_critique_request(inputs: dict) -> dict:
    """What the A2A span records about the request: a summary. The full prompt is in the Critic's own trace."""
    request: CritiqueRequest = inputs["request"]
    return {
        "candidates": request.candidates,
        "persona_ids": request.persona_ids,
        "category_ids": request.category_ids,
        "transcript_turns": len(request.transcript),
    }


def _trace_scorecard(scorecard: Scorecard | None) -> dict:
    if scorecard is None:  # the call raised; LangSmith records the error itself
        return {}
    return scorecard.model_dump(mode="json")


class CriticClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_s: float = 180.0,
        poll_interval_s: float = 0.5,
        max_attempts: int = 3,
        retry_base_delay_s: float = 1.0,
        http_client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.poll_interval_s = poll_interval_s
        self.max_attempts = max_attempts
        self.retry_base_delay_s = retry_base_delay_s
        self._sleep = sleep
        self._clock = clock
        self._http = http_client or httpx.AsyncClient(timeout=30.0)
        self._http.headers["Authorization"] = f"Bearer {token}"
        # Route to the URL we were configured with, never to one the card names:
        # a card is data from the remote side, so it validates, it doesn't redirect.
        self._a2a = A2AClient(self.base_url, http_client=self._http)
        self.card: dict | None = None

    async def discover(self) -> dict:
        if self.card is not None:
            return self.card
        try:
            response = await self._http.get(CARD_PATH)
        except httpx.TransportError as exc:
            raise CriticDiscoveryError(f"cannot reach the Critic's Agent Card: {exc}") from exc
        if response.status_code != 200:
            raise CriticDiscoveryError(f"Agent Card request returned {response.status_code}")
        card = response.json()
        if SKILL_ID not in [s.get("id") for s in card.get("skills") or []]:
            raise CriticDiscoveryError(f"the agent at {self.base_url} does not offer the {SKILL_ID!r} skill")
        version = card.get("version")
        if _major(version) != _major(CONTRACT_VERSION):
            raise CriticDiscoveryError(
                f"the Critic at {self.base_url} has contract version {version!r}, but this orchestrator "
                f"needs {CONTRACT_VERSION}. Upgrade the Critic and the orchestrator together."
            )
        bindings = [i.get("protocolBinding") for i in card.get("supportedInterfaces") or []]
        if "JSONRPC" not in bindings:
            raise CriticDiscoveryError("the agent has no JSON-RPC interface")
        self.card = card
        return card

    @traceable(
        run_type="chain",
        name="critic.score (A2A)",
        process_inputs=_trace_critique_request,
        process_outputs=_trace_scorecard,
    )
    async def score(self, request: CritiqueRequest) -> Scorecard:
        await self.discover()
        return await retry_async(
            lambda: self._attempt(request),
            attempts=self.max_attempts,
            base_delay=self.retry_base_delay_s,
            is_retryable=lambda exc: isinstance(exc, RETRYABLE),
            sleep=self._sleep,
        )

    async def _attempt(self, request: CritiqueRequest) -> Scorecard:
        message = {"role": "user", "parts": [{"text": request.to_prompt()}], "message_id": str(uuid.uuid4())}
        try:
            response = await self._a2a.send_message(message)  # type: ignore[arg-type]
        except UnexpectedResponseError as exc:
            self._raise_http(exc)
        if "error" in response:
            raise CriticTaskFailed(f"message/send failed: {response['error'].get('message')}")
        task = response["result"].get("task")
        if task is None:
            raise CriticTaskFailed("the Critic answered without creating a task")

        deadline = self._clock() + self.timeout_s
        while True:
            state = task["status"]["state"]
            if state == "completed":
                return parse_scorecard_artifact(task, request)
            if state in ("rejected", "input-required", "auth-required"):
                raise CriticRejected(f"the Critic ended the task in state {state!r}")
            if state in ("failed", "canceled"):
                raise CriticTaskFailed(f"the Critic's task ended in state {state!r}")
            if self._clock() >= deadline:
                await self._cancel(task["id"])
                raise CriticTimeout(f"no result within {self.timeout_s:g}s (task {task['id']})")
            await self._sleep(self.poll_interval_s)
            try:
                got = await self._a2a.get_task(task["id"])
            except UnexpectedResponseError as exc:
                self._raise_http(exc)
            if "error" in got:
                raise CriticTaskFailed(f"tasks/get failed: {got['error'].get('message')}")
            task = got["result"]

    def _raise_http(self, exc: UnexpectedResponseError):
        if exc.status_code in (401, 403):
            raise CriticAuthError(f"the Critic rejected our credentials ({exc.status_code})") from exc
        raise CriticTaskFailed(f"HTTP {exc.status_code} from the Critic") from exc

    async def _cancel(self, task_id: str) -> None:
        """Best effort: tell the Critic to stop working on a task we've given up on."""
        try:
            await self._http.post(
                f"{self.base_url}/",
                json={"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "tasks/cancel", "params": {"id": task_id}},
            )
        except httpx.HTTPError:
            pass

    async def aclose(self) -> None:
        await self._http.aclose()
