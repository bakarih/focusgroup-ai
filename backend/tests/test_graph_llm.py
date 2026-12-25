"""Builds the real chat model object; never calls it."""

from app.config import settings
from app.graph.llm import get_chat_model


def test_the_model_asked_for_is_the_one_built(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "not-a-real-key")
    model = get_chat_model("claude-asked-for")
    assert model.model == "claude-asked-for"
    assert model.anthropic_api_key.get_secret_value() == "not-a-real-key"
    assert model.streaming is True


def test_the_default_model_comes_from_settings(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "not-a-real-key")
    monkeypatch.setattr(settings, "model_name", "claude-from-settings")
    assert get_chat_model().model == "claude-from-settings"
