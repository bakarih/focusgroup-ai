"""Opt-in LangSmith tracing (ADR-0007): the settings in backend/.env have to reach
os.environ, because that is the only place LangSmith and LangChain look. No test
here talks to LangSmith."""

import logging
import os
import subprocess
import sys
from pathlib import Path

import langsmith.utils
import pytest

import app.agent.cli as cli
import app.critic.server as critic_server
from app.config import Settings, settings
from app.critic.agent import build_critic_agent
from app.tracing import PLACEHOLDER_KEY, configure_tracing
from tests.agent.fakes import FakeLLM, text_response
from tests.critic.helpers import correct_model

BACKEND = Path(__file__).resolve().parents[1]
TRACING_VARS = [
    "LANGSMITH_TRACING", "LANGSMITH_API_KEY", "LANGSMITH_PROJECT",
    "LANGCHAIN_TRACING_V2", "LANGCHAIN_API_KEY", "LANGCHAIN_PROJECT",
]


@pytest.fixture
def no_tracing_env(monkeypatch):
    for name in TRACING_VARS:
        monkeypatch.delenv(name, raising=False)


def _settings(tmp_path, text: str) -> Settings:
    env_file = tmp_path / ".env"
    env_file.write_text(text)
    return Settings(_env_file=env_file)


# --- the suite itself is safe -------------------------------------------------


def test_the_test_suite_runs_with_tracing_off():
    assert os.environ["LANGSMITH_TRACING"] == "false"
    assert os.environ["LANGCHAIN_TRACING_V2"] == "false"
    assert settings.langsmith_tracing is False
    assert langsmith.utils.tracing_is_enabled() is False


# --- settings -----------------------------------------------------------------


def test_tracing_is_off_by_default(tmp_path, no_tracing_env):
    s = _settings(tmp_path, "")
    assert s.langsmith_tracing is False
    assert s.langsmith_api_key == ""
    assert s.langsmith_project == "focusgroup-ai-simulation"


def test_settings_read_the_langsmith_names(tmp_path, no_tracing_env):
    s = _settings(tmp_path, "LANGSMITH_TRACING=true\nLANGSMITH_API_KEY=ls-key\nLANGSMITH_PROJECT=mine\n")
    assert (s.langsmith_tracing, s.langsmith_api_key, s.langsmith_project) == (True, "ls-key", "mine")


def test_settings_still_read_the_older_langchain_names(tmp_path, no_tracing_env):
    s = _settings(tmp_path, "LANGCHAIN_TRACING_V2=true\nLANGCHAIN_API_KEY=lc-key\nLANGCHAIN_PROJECT=old\n")
    assert (s.langsmith_tracing, s.langsmith_api_key, s.langsmith_project) == (True, "lc-key", "old")


def test_a_shell_variable_beats_the_env_file(tmp_path, no_tracing_env, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    s = _settings(tmp_path, "LANGCHAIN_TRACING_V2=true\nLANGSMITH_API_KEY=ls-key\n")
    assert s.langsmith_tracing is False


# --- configure_tracing ---------------------------------------------------------


def test_enabled_tracing_is_exported_under_both_sets_of_names():
    environ: dict[str, str] = {}
    s = Settings(langsmith_tracing=True, langsmith_api_key="ls-key", langsmith_project="mine")
    status = configure_tracing("moderator", settings=s, environ=environ)
    assert status.enabled is True
    assert status.project == "mine"
    assert environ == {
        "LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "ls-key", "LANGSMITH_PROJECT": "mine",
        "LANGCHAIN_TRACING_V2": "true", "LANGCHAIN_API_KEY": "ls-key", "LANGCHAIN_PROJECT": "mine",
    }


def test_disabled_tracing_exports_no_key_and_forces_the_flags_off():
    environ = {"LANGSMITH_TRACING": "true"}  # e.g. left over from another tool
    s = Settings(langsmith_tracing=False, langsmith_api_key="ls-key")
    status = configure_tracing("moderator", settings=s, environ=environ)
    assert status.enabled is False
    assert environ == {"LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"}


@pytest.mark.parametrize("key", ["", "   ", PLACEHOLDER_KEY])
def test_a_missing_or_placeholder_key_turns_tracing_off_with_a_warning(key, caplog):
    environ: dict[str, str] = {}
    s = Settings(langsmith_tracing=True, langsmith_api_key=key)
    with caplog.at_level(logging.WARNING, logger="app.tracing"):
        status = configure_tracing("moderator", settings=s, environ=environ)
    assert status.enabled is False
    assert "LANGSMITH_API_KEY" in status.reason
    assert environ == {"LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"}
    assert "LANGSMITH_API_KEY" in caplog.text


def test_the_key_is_never_logged(caplog):
    s = Settings(langsmith_tracing=True, langsmith_api_key="ls-super-secret")
    with caplog.at_level(logging.DEBUG, logger="app.tracing"):
        status = configure_tracing("moderator", settings=s, environ={})
    assert "ls-super-secret" not in caplog.text
    assert "ls-super-secret" not in repr(status)


# --- every process entry point calls it ------------------------------------------


def test_the_moderator_cli_configures_tracing(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "configure_tracing", lambda component: seen.append(component))
    monkeypatch.setattr(cli, "make_llm", lambda: FakeLLM([text_response("Recommendation: Option A")]))
    cli.main(["--db", str(tmp_path / "a.db"), "--reports", str(tmp_path / "r"), "run", "go"])
    assert seen == ["moderator"]


def test_the_critic_server_configures_tracing(monkeypatch):
    seen = []
    monkeypatch.setattr(critic_server, "configure_tracing", lambda component: seen.append(component))
    critic_server.create_app(agent=build_critic_agent(model=correct_model()), token="t", url="http://critic")
    assert seen == ["critic"]


def test_the_main_app_exports_tracing_settings_at_import(tmp_path):
    """A real process: import main with tracing requested through the newer names only,
    and check the older names (which LangChain also reads) were exported. Runs from an
    empty directory so no .env is read. Importing main makes no network calls."""
    env = {k: v for k, v in os.environ.items() if k not in TRACING_VARS}
    env.update(LANGSMITH_TRACING="true", LANGSMITH_API_KEY="ls-test-key", PYTHONPATH=str(BACKEND))
    code = "import os, main; print(os.environ.get('LANGCHAIN_TRACING_V2'), os.environ.get('LANGCHAIN_PROJECT'))"
    out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["true", "focusgroup-ai-simulation"]


@pytest.mark.parametrize("script", ["smoke_sdk.py", "run_grounded_eval.py"])
def test_the_paid_scripts_configure_tracing(script):
    assert "configure_tracing(" in (BACKEND / "scripts" / script).read_text()


# --- the check command ----------------------------------------------------------


def test_the_check_command_reports_the_status_without_the_key(monkeypatch, capsys):
    import app.tracing as tracing

    monkeypatch.setattr(tracing, "default_settings", Settings(langsmith_tracing=True, langsmith_api_key="ls-super-secret"))
    for name in TRACING_VARS:  # main() writes os.environ; put it back afterwards
        monkeypatch.setenv(name, os.environ.get(name, "false"))
    assert tracing.main() == 0
    out = capsys.readouterr().out
    assert "tracing: on" in out and "focusgroup-ai-simulation" in out
    assert "ls-super-secret" not in out

    monkeypatch.setattr(tracing, "default_settings", Settings(langsmith_tracing=True, langsmith_api_key=PLACEHOLDER_KEY))
    assert tracing.main() == 0
    assert "tracing: off" in capsys.readouterr().out


def test_the_check_command_runs_as_a_module(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in TRACING_VARS}
    env.update(LANGSMITH_TRACING="false", PYTHONPATH=str(BACKEND))
    out = subprocess.run(
        [sys.executable, "-m", "app.tracing"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout == "tracing: off (LANGSMITH_TRACING is not set to true)\n"


# --- span processors ----------------------------------------------------------


def test_output_processors_accept_a_call_that_raised():
    """When a traced call raises, LangSmith hands the output processor None, tracing
    on or off. A processor that chokes on it logs a warning on every failed run."""
    from app.agent.loop import _trace_run_result
    from app.agent.tools import _trace_tool_result
    from app.critic.client import _trace_scorecard
    from app.sdk_orchestrator.runner import _trace_result

    for processor in (_trace_run_result, _trace_tool_result, _trace_scorecard, _trace_result):
        assert processor(None) == {}, processor.__name__
