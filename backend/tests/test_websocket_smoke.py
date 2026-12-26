import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import simulations, websocket
from app.services.session_store import SESSIONS, SessionRecord
from main import app

# The routes without main.app's lifespan: the MCP session manager it starts can only run once per process.
api = FastAPI()
api.include_router(simulations.router)
api.include_router(websocket.router)


def make_tiny_payload() -> dict:
    return {
        "company_context": "Test Co",
        "framework_description": "Testing via websocket",
        "candidates": [{"name": "Option A"}, {"name": "Option B"}],
        "personas": [
            {"id": "p1", "name": "Persona One", "description": "d", "weight": 60},
            {"id": "p2", "name": "Persona Two", "description": "d", "weight": 40},
        ],
        "phase1_turns_per_persona": 1,
        "phase3_rounds": 1,
    }


def test_websocket_streams_full_event_sequence_in_order():
    # Use TestClient as a context manager: it keeps one AnyIO portal alive for
    # the whole block, so the asyncio.create_task() started by the POST
    # handler keeps running and is observable by the later websocket_connect
    # call. Without `with`, each call can get its own short-lived portal and
    # the background task never gets a chance to progress.
    with TestClient(app) as client:
        response = client.post("/api/simulations", json=make_tiny_payload())
        assert response.status_code == 200
        session_id = response.json()["session_id"]

        event_types = []
        with client.websocket_connect(f"/ws/simulations/{session_id}") as websocket:
            while True:
                event = websocket.receive_json()
                event_types.append(event["type"])
                if event["type"] in ("done", "error"):
                    break

    assert "error" not in event_types
    # The 60/40 weights above aren't pre-normalized, so a config-normalized
    # event lands before session-status — assert presence/order, not position 0.
    assert "config-normalized" in event_types
    assert event_types.index("config-normalized") < event_types.index("session-status")
    assert event_types.count("phase-start") == 3
    assert event_types.count("phase-complete") == 3
    # personas(2) x candidates(2) x 1 round, for each of phases 1-2, plus personas(2) x 1 round for phase 3
    assert event_types.count("persona-turn-complete") == 2 * 2 * 1 * 2 + 2 * 1

    first_phase_start = event_types.index("phase-start")
    last_phase_complete = len(event_types) - 1 - event_types[::-1].index("phase-complete")
    scorecard_index = event_types.index("scorecard-ready")

    assert first_phase_start < last_phase_complete < scorecard_index
    assert event_types[-1] == "done"


def receive_run(client, session_id) -> list[dict]:
    events = []
    with client.websocket_connect(f"/ws/simulations/{session_id}") as websocket:
        while not events or events[-1]["type"] not in ("done", "error"):
            events.append(websocket.receive_json())
    return events


def websocket_scope(session_id) -> dict:
    path = f"/ws/simulations/{session_id}"
    return {"type": "websocket", "path": path, "headers": [], "query_string": b"", "subprotocols": []}


async def messages_until_the_server_is_done(session_id) -> list[dict]:
    """Connect over ASGI and wait for the server's handler to return, as a client that only listens."""
    sent = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    await asyncio.wait_for(app(websocket_scope(session_id), receive, send), 1)
    return sent


# Without this, the browser sees a dropped connection. Safari reports that as an error.
NORMAL_CLOSE = {"type": "websocket.close", "code": 1000, "reason": ""}


async def wait_for_a_subscriber(record: SessionRecord) -> None:
    async with asyncio.timeout(1):
        while not record.subscribers:
            await asyncio.sleep(0)


def events_in(messages: list[dict]) -> list[dict]:
    return [json.loads(m["text"]) for m in messages if m["type"] == "websocket.send"]


async def test_an_unknown_session_gets_an_error_and_then_the_socket_closes():
    sent = await messages_until_the_server_is_done("nope")

    assert events_in(sent) == [{"type": "error", "message": "session not found"}]
    assert sent[-1]["type"] == "websocket.close"


@pytest.mark.parametrize("last", [{"type": "done"}, {"type": "error", "message": "it broke"}], ids=["done", "error"])
async def test_connecting_after_the_run_finished_replays_every_event_then_closes(monkeypatch, last):
    record = SessionRecord("finished", {})
    record.event_log = [{"type": "session-status", "status": "planning"}, {"type": "phase-planned"}, last]
    monkeypatch.setitem(SESSIONS, "finished", record)

    sent = await messages_until_the_server_is_done("finished")

    assert sent[0]["type"] == "websocket.accept"
    assert events_in(sent) == record.event_log
    assert sent[-1] == NORMAL_CLOSE
    assert record.subscribers == []


@pytest.mark.parametrize("last", [{"type": "done"}, {"type": "error", "message": "it broke"}], ids=["done", "error"])
async def test_the_socket_closes_when_a_run_being_watched_live_ends(monkeypatch, last):
    record = SessionRecord("live", {})
    monkeypatch.setitem(SESSIONS, "live", record)

    connection = asyncio.create_task(messages_until_the_server_is_done("live"))
    await wait_for_a_subscriber(record)
    await record.emit({"type": "phase-planned"})
    await record.emit(last)
    sent = await connection

    assert events_in(sent) == [{"type": "phase-planned"}, last]
    assert sent[-1] == NORMAL_CLOSE
    assert record.subscribers == []


async def test_a_client_that_leaves_right_after_the_last_event_causes_no_error(monkeypatch):
    record = SessionRecord("early-leaver", {})
    record.event_log = [{"type": "done"}]
    monkeypatch.setitem(SESSIONS, "early-leaver", record)
    sent = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message["type"])
        if message["type"] == "websocket.close":
            raise OSError("client went away")

    await asyncio.wait_for(app(websocket_scope("early-leaver"), receive, send), 1)

    assert sent == ["websocket.accept", "websocket.send", "websocket.close"]
    assert record.subscribers == []


def test_weights_that_already_sum_to_one_are_not_reported_as_normalized():
    payload = make_tiny_payload()
    payload["personas"][0]["weight"], payload["personas"][1]["weight"] = 0.6, 0.4
    with TestClient(api) as client:
        session_id = client.post("/api/simulations", json=payload).json()["session_id"]
        events = receive_run(client, session_id)
    assert events[0] == {"type": "session-status", "status": "planning"}
    assert "config-normalized" not in [e["type"] for e in events]


def test_a_run_that_fails_reports_an_error_event_and_status(monkeypatch):
    def broken_model(*args, **kwargs):
        raise RuntimeError("model backend fell over")

    monkeypatch.setattr("app.graph.nodes.planner.get_chat_model", broken_model)
    with TestClient(api) as client:
        session_id = client.post("/api/simulations", json=make_tiny_payload()).json()["session_id"]
        events = receive_run(client, session_id)
        session = client.get(f"/api/simulations/{session_id}").json()

    assert events[-1] == {"type": "error", "message": "model backend fell over"}
    assert session["status"] == "error"
    assert session["state"]["error"] == "model backend fell over"


async def test_a_client_that_disconnects_midway_stops_being_a_subscriber(monkeypatch):
    record = SessionRecord("leaver", {})
    record.event_log.append({"type": "session-status", "status": "planning"})
    monkeypatch.setitem(SESSIONS, "leaver", record)
    sent = []
    replayed = asyncio.Event()

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        if message["type"] == "websocket.send":
            if sent:
                raise OSError("client went away")  # what an ASGI server raises once the peer is gone
            sent.append(message)
            replayed.set()

    connection = asyncio.create_task(app(websocket_scope("leaver"), receive, send))
    await asyncio.wait_for(replayed.wait(), 1)
    assert len(record.subscribers) == 1

    await record.emit({"type": "phase-planned"})
    await asyncio.wait_for(connection, 1)  # ends cleanly, no exception
    assert record.subscribers == []
