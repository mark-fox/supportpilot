from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    database_url: str = Field(alias="DATABASE_URL")
    frontend_origin: str = Field(alias="FRONTEND_ORIGIN")

    openai_api_key: SecretStr | None = Field(
        default=None,
        alias="OPENAI_API_KEY",
    )
    openai_model: str = Field(
        default="gpt-6.1-terra",
        alias="OPENAI_MODEL",
        min_length=1,
    )
    openai_timeout_seconds: float = Field(
        default=30.0,
        alias="OPENAI_TIMEOUT_SECONDS",
        gt=0,
    )
    openai_max_retries: int = Field(
        default=2,
        alias="OPENAI_MAX_RETRIES",
        ge=0,
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return a cached application settings instance."""
    return Settings()
