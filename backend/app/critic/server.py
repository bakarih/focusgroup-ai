"""The Critic's A2A server (ADR-0006).

Run it as its own process:
    CRITIC_A2A_TOKEN=... uvicorn --factory app.critic.server:create_app --port 8001

The Agent Card at /.well-known/agent-card.json is public so clients can
discover the Critic; every JSON-RPC call needs the bearer token.
"""

import hmac
import json

from fasta2a.pydantic_ai import agent_to_a2a
from fasta2a.schema import Skill
from starlette.middleware import Middleware
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import settings
from app.critic.agent import build_critic_agent
from app.critic.scorecard import CONTRACT_VERSION
from app.critic.tracing import critic_instrumentation
from app.tracing import configure_tracing

SKILL_ID = "score-focus-group"
CARD_PATH = "/.well-known/agent-card.json"


class BearerAuthMiddleware:
    """Pure ASGI middleware: constant-time token check on everything except the Agent Card."""

    def __init__(self, app: ASGIApp, token: str, public_paths: tuple[str, ...] = (CARD_PATH,)):
        self.app = app
        self.expected = f"Bearer {token}".encode()
        self.public_paths = public_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] not in self.public_paths:
            supplied = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not hmac.compare_digest(supplied, self.expected):
                body = json.dumps({"error": "unauthorized"}).encode()
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b"Bearer"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def create_app(agent=None, token: str | None = None, url: str | None = None):
    token = settings.critic_a2a_token if token is None else token
    if not token:
        raise RuntimeError("CRITIC_A2A_TOKEN must be set: the Critic refuses to start without auth")
    tracing = configure_tracing("critic")
    if agent is None:
        # Traced only when LANGSMITH_TRACING is on (ADR-0007). A caller's own agent is left as it came.
        agent = build_critic_agent(instrument=critic_instrumentation(tracing))

    app = agent_to_a2a(
        agent,
        name="FocusGroup Critic",
        url=url or settings.critic_a2a_url,
        version=CONTRACT_VERSION,
        description="Scores a focus-group debate transcript into a typed, validated Scorecard.",
        skills=[
            Skill(
                id=SKILL_ID,
                name="Score a focus group",
                description=(
                    "Input: a <critique_request> JSON block (company context, candidates, personas, "
                    "transcript, scoring categories). Output: a Scorecard as a data artifact {'result': Scorecard}."
                ),
                tags=["evaluation", "scoring", "focus-group"],
                input_modes=["text/plain"],
                output_modes=["application/json"],
            )
        ],
        middleware=[Middleware(BearerAuthMiddleware, token=token)],
    )
    # agent_to_a2a doesn't take security settings, so set them on the app before the card is first served.
    app.security_schemes = {
        "bearer": {"http_auth_security_scheme": {"scheme": "bearer", "description": "CRITIC_A2A_TOKEN"}}
    }
    app.security_requirements = [{"schemes": {"bearer": []}}]
    return app
