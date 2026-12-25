import os
import subprocess
import sys
from pathlib import Path

import pytest

import app.agent.cli as cli
from app.agent.store import EventStore
from tests.agent.fakes import FakeLLM, text_response, tool_use_response

BACKEND = Path(__file__).resolve().parents[2]


def test_run_then_show_then_resume(tmp_path, monkeypatch, capsys):
    db = tmp_path / "agent.db"
    llm = FakeLLM([
        tool_use_response([("tu_1", "compute_composite", {"ratings": [{"persona_id": "p", "rating": 7, "weight": 1}]})]),
        text_response("Recommendation: Option A"),
    ])
    monkeypatch.setattr(cli, "make_llm", lambda: llm)

    assert cli.main(["--db", str(db), "--reports", str(tmp_path / "r"), "run", "Pick a name", "--run-id", "cli-1"]) == 0
    out = capsys.readouterr().out
    assert "completed" in out
    assert "Recommendation: Option A" in out

    assert cli.main(["--db", str(db), "show", "cli-1"]) == 0
    shown = capsys.readouterr().out
    assert "llm_response" in shown and "tool_completed" in shown
    assert "compute_composite" in shown  # the audit rows

    assert cli.main(["--db", str(db), "resume", "cli-1"]) == 0  # finished runs resume to their result
    assert "completed" in capsys.readouterr().out


def test_failed_runs_exit_non_zero(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "make_llm", lambda: FakeLLM([]))  # the first model call fails
    code = cli.main(["--db", str(tmp_path / "a.db"), "--reports", str(tmp_path / "r"), "run", "go"])
    assert code == 1


def test_runs_lists_recent_runs(tmp_path, capsys):
    db = tmp_path / "agent.db"
    store = EventStore(db)
    store.create_run("first goal", run_id="r-1")
    store.close()
    assert cli.main(["--db", str(db), "runs"]) == 0
    assert "r-1" in capsys.readouterr().out


async def test_confirm_policies():
    assert await cli.make_confirm(auto_yes=True)("save_recommendation", {}) is True
    answers = iter(["n"])
    assert await cli.make_confirm(auto_yes=False, ask=lambda prompt: next(answers))("save_recommendation", {}) is False
    answers = iter(["y"])
    assert await cli.make_confirm(auto_yes=False, ask=lambda prompt: next(answers))("save_recommendation", {}) is True


def test_no_critic_client_without_a_token(monkeypatch):
    monkeypatch.setattr(cli.settings, "critic_a2a_token", "")
    assert cli.make_critic() is None


def test_a_token_gives_a_critic_client_for_the_configured_critic(monkeypatch):
    monkeypatch.setattr(cli.settings, "critic_a2a_token", "test-token")
    monkeypatch.setattr(cli.settings, "critic_a2a_url", "http://critic.test/")
    monkeypatch.setattr(cli.settings, "critic_timeout_s", 7.0)
    client = cli.make_critic()
    assert client.base_url == "http://critic.test"
    assert client.timeout_s == 7.0
    assert client._http.headers["Authorization"] == "Bearer test-token"


@pytest.mark.parametrize("command", ["show", "resume"])
def test_an_unknown_run_is_reported_on_stderr(command, tmp_path, capsys):
    assert cli.main(["--db", str(tmp_path / "a.db"), command, "nope"]) == 1
    captured = capsys.readouterr()
    assert captured.err == "no run 'nope'\n"
    assert captured.out == ""


def test_show_leaves_out_the_audit_section_when_there_are_no_rows(tmp_path, capsys):
    db = tmp_path / "a.db"
    store = EventStore(db)
    store.create_run("goal", run_id="r-1")
    store.append("r-1", "run_started", {"goal": "goal"})
    store.close()
    assert cli.main(["--db", str(db), "show", "r-1"]) == 0
    out = capsys.readouterr().out
    assert "run_started" in out
    assert "audit:" not in out


def test_resume_refuses_an_sdk_run(tmp_path, monkeypatch, capsys):
    db = tmp_path / "a.db"
    store = EventStore(db)
    store.create_run("goal", run_id="sdk-1", agent="sdk")
    store.close()
    llm = FakeLLM([])
    monkeypatch.setattr(cli, "make_llm", lambda: llm)

    assert cli.main(["--db", str(db), "resume", "sdk-1"]) == 1
    assert "'sdk-1' is a 'sdk' run; resume it with scripts/smoke_sdk.py" in capsys.readouterr().err
    assert llm.calls == []
    store = EventStore(db)
    assert store.events("sdk-1") == []
    store.close()


def test_the_module_exits_with_the_command_status(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    out = subprocess.run(
        [sys.executable, "-m", "app.agent.cli", "--db", str(tmp_path / "a.db"), "show", "nope"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,  # tmp_path: no .env to read
    )
    assert out.returncode == 1
    assert "no run 'nope'" in out.stderr
