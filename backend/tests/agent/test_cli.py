import app.agent.cli as cli
from app.agent.store import EventStore
from tests.agent.fakes import FakeLLM, text_response, tool_use_response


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
