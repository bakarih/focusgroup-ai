from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    anthropic_api_key: str = ""

    # LangSmith tracing (ADR-0007): off unless the operator turns it on with their own key.
    # Both the LANGSMITH_* names and the older LANGCHAIN_* names are accepted.
    langsmith_tracing: bool = Field(
        False, validation_alias=AliasChoices("langsmith_tracing", "LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2")
    )
    langsmith_api_key: str = Field(
        "", validation_alias=AliasChoices("langsmith_api_key", "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY")
    )
    langsmith_project: str = Field(
        "focusgroup-ai-simulation",
        validation_alias=AliasChoices("langsmith_project", "LANGSMITH_PROJECT", "LANGCHAIN_PROJECT"),
    )

    model_name: str = "claude-sonnet-5"
    port: int = 8000

    # Hand-rolled Moderator agent (ADR-0001)
    agent_model: str = "claude-opus-5-5"
    agent_effort: str = "medium"
    agent_max_tokens: int = 16000
    agent_use_fallbacks: bool = True
    agent_db_path: str = "data/agent.db"
    agent_max_context_tokens: int = 60_000
    reports_dir: str = "reports"

    # Critic over A2A (ADR-0006)
    critic_model: str = "anthropic:claude-opus-5-5"
    critic_a2a_url: str = "http://127.0.0.1:8001"
    critic_a2a_token: str = ""
    critic_timeout_s: float = 180.0
    critic_transcript_tokens: int = 30_000

    # Claude Agent SDK orchestrator (ADR-0005)
    sdk_model: str = "claude-opus-5-5"
    sdk_mcp_url: str = "http://127.0.0.1:8000/mcp"
    sdk_max_turns: int = 20
    sdk_max_budget_usd: float = 2.0


settings = Settings()
