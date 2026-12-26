"""The client against a Critic that misbehaves: canned HTTP answers, a fake clock, no waiting."""

import json

import httpx
import pytest

from app.critic.client import (
    CriticAuthError,
    CriticClient,
    CriticDiscoveryError,
    CriticRejected,
    CriticTaskFailed,
    CriticTimeout,
)
from app.critic.server import SKILL_ID
from tests.critic.helpers import scorecard_args
from tests.critic.test_a2a_roundtrip import TOKEN, _request

CARD = {
    "version": "2.0.0",
    "skills": [{"id": SKILL_ID}],
    "supportedInterfaces": [{"protocolBinding": "JSONRPC"}],
}


def rpc(**body):
    return 200, {"jsonrpc": "2.0", "id": "1", **body}


def task(state, **extra):
    return {"id": "task-1", "contextId": "c", "status": {"state": state}, **extra}


def scorecard_part():
    return {"data": {"result": scorecard_args(["Option A", "Option B"], ["p1", "p2"])}}


COMPLETED = task("completed", artifacts=[{"artifactId": "a", "parts": [scorecard_part()]}])


class FakeCritic:
    """One canned (status, body) or exception per kind of call; records the calls made."""

    def __init__(self, *, card=(200, CARD), send=None, get=None, cancel=None):
        self.replies = {
            "card": card,
            "message/send": send or rpc(result={"task": task("working")}),
            "tasks/get": get or rpc(result=COMPLETED),
            "tasks/cancel": cancel or rpc(result=task("canceled")),
        }
        self.calls: list[str] = []
        self.params: list[dict] = []
        self.now = 0.0
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.handle), base_url="http://critic")

    def handle(self, request):
        body = {"method": "card"} if request.method == "GET" else json.loads(request.content)
        kind = body["method"]
        self.calls.append(kind)
        self.params.append(body.get("params", {}))
        reply = self.replies[kind]
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply[0], json=reply[1])

    async def sleep(self, seconds):
        self.now += seconds

    def client(self, **kwargs):
        return CriticClient(
            "http://critic", TOKEN, http_client=self.http, sleep=self.sleep, clock=lambda: self.now, **kwargs
        )


@pytest.mark.parametrize(
    ("card", "message"),
    [
        (httpx.ConnectError("refused"), "cannot reach the Critic's Agent Card: refused"),
        ((503, {}), "Agent Card request returned 503"),
        ((200, {**CARD, "supportedInterfaces": [{"protocolBinding": "GRPC"}]}), "no JSON-RPC interface"),
    ],
    ids=["unreachable", "not 200", "no JSON-RPC"],
)
async def test_an_unusable_agent_card_stops_before_any_task_is_sent(card, message):
    critic = FakeCritic(card=card)
    with pytest.raises(CriticDiscoveryError, match=message):
        await critic.client().score(_request())
    assert critic.calls == ["card"]


@pytest.mark.parametrize(
    ("version", "shown"),
    [("1.0.0", "'1.0.0'"), ("3.0.0", "'3.0.0'"), ("two", "'two'"), ("2.0.0junk", "'2.0.0junk'"), (2, "2"), (None, "None")],
    ids=["older", "newer", "not a version", "trailing text", "not a string", "missing"],
)
async def test_a_critic_on_another_contract_version_is_refused_at_discovery(version, shown):
    card = {k: v for k, v in CARD.items() if k != "version"}
    critic = FakeCritic(card=(200, card if version is None else {**card, "version": version}))
    client = critic.client(max_attempts=3)

    with pytest.raises(CriticDiscoveryError) as error:
        await client.score(_request())

    message = str(error.value)
    assert f"contract version {shown}" in message and "2.0.0" in message
    assert "Upgrade the Critic and the orchestrator together" in message
    assert critic.calls == ["card"]  # no task sent, nothing retried
    assert client.card is None


async def test_an_unrelated_agent_is_reported_as_one_whatever_its_version():
    critic = FakeCritic(card=(200, {**CARD, "version": "1.0.0", "skills": []}))
    with pytest.raises(CriticDiscoveryError, match="does not offer the"):
        await critic.client().discover()


@pytest.mark.parametrize("version", ["2.0.1", "2.7.0"])
async def test_a_different_minor_or_patch_version_is_accepted(version):
    critic = FakeCritic(card=(200, {**CARD, "version": version}))
    assert (await critic.client().discover())["version"] == version


async def test_a_working_task_is_polled_until_it_completes():
    critic = FakeCritic()
    scorecard = await critic.client().score(_request())
    assert [c.candidate_name for c in scorecard.candidates] == ["Option A", "Option B"]
    assert critic.calls == ["card", "message/send", "tasks/get"]


async def test_the_agent_card_is_read_once_per_client():
    critic = FakeCritic(send=rpc(result={"task": COMPLETED}))
    client = critic.client()
    await client.score(_request())
    await client.score(_request())
    assert critic.calls == ["card", "message/send", "message/send"]


async def test_the_scorecard_is_found_among_other_artifacts_and_parts():
    artifacts = [
        {"artifactId": "empty", "parts": []},
        {"artifactId": "notes", "parts": [{"text": "thinking"}, {"data": {"other": 1}}]},
        {"artifactId": "card", "parts": [{"text": "here it is"}, scorecard_part()]},
    ]
    critic = FakeCritic(send=rpc(result={"task": task("completed", artifacts=artifacts)}))
    scorecard = await critic.client().score(_request())
    assert len(scorecard.candidates) == 2


@pytest.mark.parametrize(
    ("replies", "message"),
    [
        ({"send": rpc(error={"code": -32000, "message": "queue is full"})}, "message/send failed: queue is full"),
        ({"send": rpc(result={})}, "without creating a task"),
        ({"send": (500, {})}, "HTTP 500 from the Critic"),
        ({"send": rpc(result={"task": task("failed")})}, "ended in state 'failed'"),
        ({"send": rpc(result={"task": task("canceled")})}, "ended in state 'canceled'"),
        ({"get": (502, {})}, "HTTP 502 from the Critic"),
        ({"get": rpc(error={"code": -32001, "message": "Task not found"})}, "tasks/get failed: Task not found"),
    ],
    ids=["send error", "no task", "send HTTP error", "failed", "canceled", "poll HTTP error", "poll error"],
)
async def test_a_failure_is_retried_as_a_new_task_until_attempts_run_out(replies, message):
    critic = FakeCritic(**replies)
    with pytest.raises(CriticTaskFailed, match=message):
        await critic.client(max_attempts=3).score(_request())
    assert critic.calls.count("message/send") == 3
    assert critic.calls.count("card") == 1
    assert critic.now > 0  # it waited between attempts


@pytest.mark.parametrize("state", ["rejected", "input-required", "auth-required"])
async def test_a_task_the_critic_will_not_finish_is_not_retried(state):
    critic = FakeCritic(get=rpc(result=task(state)))
    with pytest.raises(CriticRejected, match=f"in state '{state}'"):
        await critic.client().score(_request())
    assert critic.calls.count("message/send") == 1


async def test_credentials_refused_while_polling_are_not_retried():
    critic = FakeCritic(get=(403, {}))
    with pytest.raises(CriticAuthError, match="403"):
        await critic.client().score(_request())
    assert critic.calls.count("message/send") == 1


@pytest.mark.parametrize("cancel", [None, httpx.ConnectError("gone")], ids=["cancel works", "cancel fails"])
async def test_a_task_past_the_deadline_is_cancelled_and_times_out(cancel):
    critic = FakeCritic(get=rpc(result=task("working")), cancel=cancel)
    client = critic.client(timeout_s=2, poll_interval_s=1, max_attempts=1)
    with pytest.raises(CriticTimeout, match=r"no result within 2s \(task task-1\)"):
        await client.score(_request())
    assert critic.calls[-1] == "tasks/cancel"
    assert critic.params[-1] == {"id": "task-1"}


async def test_aclose_closes_the_http_client():
    critic = FakeCritic()
    await critic.client().aclose()
    assert critic.http.is_closed
