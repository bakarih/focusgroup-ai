import sqlite3

import pytest

from app.agent.store import EventStore


@pytest.fixture
def store(tmp_path):
    s = EventStore(tmp_path / "agent.db")
    yield s
    s.close()


def test_create_run_and_read_it_back(store):
    run_id = store.create_run("pick a name", agent="moderator")
    run = store.get_run(run_id)
    assert run["goal"] == "pick a name"
    assert run["agent"] == "moderator"
    assert run["status"] == "running"


def test_create_run_with_explicit_id_is_idempotent(store):
    assert store.create_run("g", run_id="r1") == "r1"
    assert store.create_run("g", run_id="r1") == "r1"
    assert store.get_run("r1")["goal"] == "g"


def test_events_are_appended_in_order_with_sequence_numbers(store):
    run_id = store.create_run("g")
    store.append(run_id, "run_started", {"goal": "g"})
    store.append(run_id, "llm_response", {"n": 1})
    events = store.events(run_id)
    assert [e.kind for e in events] == ["run_started", "llm_response"]
    assert [e.seq for e in events] == [1, 2]
    assert events[1].payload == {"n": 1}


def test_append_with_same_idempotency_key_returns_existing_event(store):
    run_id = store.create_run("g")
    first = store.append(run_id, "tool_started", {"id": "t1"}, idempotency_key="r:t1:started")
    second = store.append(run_id, "tool_started", {"id": "DIFFERENT"}, idempotency_key="r:t1:started")
    assert second.seq == first.seq
    assert second.payload == {"id": "t1"}
    assert len(store.events(run_id)) == 1


def test_events_survive_reopening_the_database(tmp_path):
    path = tmp_path / "agent.db"
    s1 = EventStore(path)
    run_id = s1.create_run("g")
    s1.append(run_id, "run_started", {"goal": "g"})
    s1.close()

    s2 = EventStore(path)
    assert [e.kind for e in s2.events(run_id)] == ["run_started"]
    s2.close()


def test_events_are_committed_immediately(tmp_path):
    """A second connection sees the event without the first one closing: durable on return."""
    path = tmp_path / "agent.db"
    s = EventStore(path)
    run_id = s.create_run("g")
    s.append(run_id, "run_started", {"goal": "g"})

    other = sqlite3.connect(path)
    count = other.execute("SELECT COUNT(*) FROM events WHERE run_id = ?", (run_id,)).fetchone()[0]
    other.close()
    s.close()
    assert count == 1


def test_set_status(store):
    run_id = store.create_run("g")
    store.set_status(run_id, "completed")
    assert store.get_run(run_id)["status"] == "completed"


def test_artifacts_round_trip(store):
    run_id = store.create_run("g")
    store.put_artifact(run_id, "simulation:abc", {"turns": [1, 2]})
    assert store.get_artifact(run_id, "simulation:abc") == {"turns": [1, 2]}
    assert store.get_artifact(run_id, "missing") is None


def test_audit_rows(store):
    run_id = store.create_run("g")
    store.audit(run_id, "save_recommendation", "declined", "deadbeef", 3, "user said no")
    rows = store.audit_rows(run_id)
    assert rows == [
        {
            "tool": "save_recommendation",
            "decision": "declined",
            "args_digest": "deadbeef",
            "duration_ms": 3,
            "detail": "user said no",
        }
    ]


def test_sdk_session_ids(store):
    run_id = store.create_run("g", agent="sdk")
    assert store.get_sdk_session(run_id) is None
    store.save_sdk_session(run_id, "sess-1")
    store.save_sdk_session(run_id, "sess-2")
    assert store.get_sdk_session(run_id) == "sess-2"


def test_list_runs_newest_first(store):
    a = store.create_run("first")
    b = store.create_run("second")
    assert [r["run_id"] for r in store.list_runs()][:2] == [b, a]
