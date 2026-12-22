from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderName = Literal["openai", "anthropic"]


class Settings(BaseSettings):

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openai_api_key: str | None = None
    anthropic_api_key: str | None = None

    supervisor_provider: ProviderName = "openai"
    supervisor_model: str = "gpt-4o"

    worker_provider: ProviderName = "openai"
    worker_model: str = "gpt-4o-mini"

    fallback_provider: ProviderName = "openai"
    fallback_model: str = "gpt-4o"

    embedding_model: str = "text-embedding-3-small"

    postgres_user: str = "aos"
    postgres_password: str = "aos_password"
    postgres_db: str = "agent_orchestration"
    database_url: str = "postgresql://aos:aos_password@localhost:5434/agent_orchestration"
    redis_url: str = "redis://localhost:6380/0"

    chroma_host: str = "localhost"
    chroma_port: int = 8001

    max_iterations: int = 8
    hitl_confidence_threshold: float = 0.75
    hitl_require_approval_for_critical: bool = True

    # Optional GitHub integration (webhooks + PR diff fetch + posting review comments)
    github_token: str | None = None
    github_webhook_secret: str | None = None

    # Security hardening settings
    # Fernet key (base64 url-safe 32 bytes) used to encrypt API tokens at rest in Postgres
    aos_encryption_key: str | None = None
    # Fail-closed by default: unsigned /webhooks/github requests are rejected unless explicitly allowed
    allow_unsigned_webhooks: bool = False
    # Optional API key for remote deployments; when set, require Bearer/X-API-Key on API endpoints
    aos_api_key: str | None = None
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000"

    def is_provider_configured(self, provider: ProviderName) -> bool:
        """Check whether a non-placeholder API key exists for the given provider."""
        key = self.openai_api_key if provider == "openai" else self.anthropic_api_key
        return bool(key and not key.startswith("sk-your-") and not key.startswith("sk-ant-your-"))

    @property
    def is_github_configured(self) -> bool:
        """Check whether a GitHub token is configured for posting PR comments / private repos."""
        return bool(self.github_token and not self.github_token.startswith("ghp_your-"))


@lru_cache
def get_settings() -> Settings:
    """Return a cached singleton Settings instance so `.env` is parsed once."""
    return Settings()
