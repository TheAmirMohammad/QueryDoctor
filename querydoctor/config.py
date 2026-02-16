from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Target database: connect with the read-only role only.
    target_dsn: str = "postgresql://querydoctor_ro:readonly@localhost:5433/shop"
    # Sandbox server: needs CREATEDB; clones SANDBOX_TEMPLATE_DB for each verification.
    sandbox_admin_dsn: str = "postgresql://postgres:postgres@localhost:5434/postgres"
    sandbox_template_db: str = "sample"
    history_path: str = "data/history.db"
    examples_path: str = "data/examples.sql"

    statement_timeout_ms: int = 5000
    sandbox_timeout_ms: int = 60000
    top_n: int = 10
    min_speedup: float = 1.5  # verified only if after is at least this many times faster
    max_tool_steps: int = 6
    n_plus_one_min_calls: int = 1000
    write_heavy_ratio: float = 0.7

    llm_provider: str = "stub"  # stub | openai
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    llm_timeout_s: float = 60.0

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
