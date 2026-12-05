"""The key in backend/.env (read by Settings) must reach every new model client,
not only the v1 graph. pydantic-settings doesn't export .env into os.environ, so
each client has to be handed the key explicitly."""

from pydantic_ai.models.anthropic import AnthropicModel

import app.agent.cli as cli
from app.agent.llm import AnthropicLLM
from app.agent.store import EventStore
from app.config import settings
from app.critic.agent import build_critic_agent
from app.sdk_orchestrator.options import build_options


def test_anthropic_llm_uses_an_explicit_key():
    llm = AnthropicLLM(model="claude-opus-5-5", api_key="from-dotenv")
    assert llm._client.api_key == "from-dotenv"


def test_cli_passes_the_settings_key_to_the_moderator(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "from-dotenv")
    assert cli.make_llm()._client.api_key == "from-dotenv"


def test_critic_uses_the_settings_key(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "from-dotenv")
    agent = build_critic_agent()
    assert isinstance(agent.model, AnthropicModel)
    assert agent.model.client.api_key == "from-dotenv"


def test_sdk_subprocess_gets_the_settings_key(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "anthropic_api_key", "from-dotenv")
    store = EventStore(tmp_path / "a.db")
    options = build_options(store=store, run_id=store.create_run("g", agent="sdk"))
    assert options.env.get("ANTHROPIC_API_KEY") == "from-dotenv"
    store.close()


def test_without_a_settings_key_clients_fall_back_to_the_environment(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    store = EventStore(tmp_path / "a.db")
    options = build_options(store=store, run_id=store.create_run("g", agent="sdk"))
    assert "ANTHROPIC_API_KEY" not in options.env
    assert build_critic_agent().name == "focusgroup-critic"
    store.close()
