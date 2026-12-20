"""Settings, read from environment variables (and a local .env file in development)."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # The app connects as a role WITHOUT superuser/BYPASSRLS, so Postgres row-level
    # security is enforced on every query. Migrations run as the table owner.
    database_url: str = "postgresql+psycopg://inbox_app:inbox_app@localhost:5432/inbox"
    migration_database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/inbox"

    # "rules" is a keyword baseline that needs no model (used for the demo, tests and as the
    # eval baseline). "openai_compat" talks to any OpenAI-compatible server: OpenAI itself,
    # a local Ollama, or vLLM running on our own GPU boxes.
    llm_provider: Literal["rules", "openai_compat"] = "rules"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = ""
    llm_model: str = "qwen2.5:7b"
    # json_schema = structured outputs; json_object = JSON mode only; none = prompt-only
    llm_json_mode: Literal["json_schema", "json_object", "none"] = "json_schema"
    llm_timeout_s: float = 60.0

    # Enables /api/demo/* (simulate inbound email) and the seeded demo API keys.
    demo_mode: bool = True

    # Microsoft Graph (optional: only needed to connect a real Outlook mailbox)
    graph_client_id: str = ""
    graph_authority: str = "https://login.microsoftonline.com/consumers"
    graph_token_cache_path: str = ".secrets/msal_token_cache.json"

    worker_poll_interval_s: float = 1.0
    job_max_attempts: int = 4

    cors_origins: str = "http://localhost:5173"
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
