from fastapi.testclient import TestClient

from app.examples import load_hiring_tool_example
from tests.test_websocket_smoke import api, make_tiny_payload, receive_run


def test_a_known_session_returns_its_status_and_state():
    with TestClient(api) as client:
        session_id = client.post("/api/simulations", json=make_tiny_payload()).json()["session_id"]
        receive_run(client, session_id)  # wait for the run to finish
        response = client.get(f"/api/simulations/{session_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["session_id"] == session_id
    assert body["status"] == "done"
    assert {c["candidate_name"] for c in body["state"]["scorecard"]} == {"Option A", "Option B"}


def test_an_unknown_session_is_404():
    with TestClient(api) as client:
        response = client.get("/api/simulations/nope")
    assert response.status_code == 404
    assert response.json() == {"detail": "session not found"}


def test_the_hiring_tool_example_is_served():
    with TestClient(api) as client:
        response = client.get("/api/examples/hiring-tool")
    assert response.status_code == 200
    assert response.json() == load_hiring_tool_example()
