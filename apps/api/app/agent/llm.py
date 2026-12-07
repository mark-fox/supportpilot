from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from openai import AsyncOpenAI

from app.config import Settings, get_settings


class LLMConfigurationError(RuntimeError):
    """Raised when required LLM configuration is missing."""


@asynccontextmanager
async def openai_client(
    settings: Settings | None = None,
) -> AsyncIterator[AsyncOpenAI]:
    """Provide a configured asynchronous OpenAI client."""

    if settings is None:
        settings = get_settings()

    if settings.openai_api_key is None:
        raise LLMConfigurationError(
            "OPENAI_API_KEY is not configured.",
        )

    api_key = settings.openai_api_key.get_secret_value()

    if not api_key.strip():
        raise LLMConfigurationError(
            "OPENAI_API_KEY is not configured.",
        )

    async with AsyncOpenAI(
        api_key=api_key,
        timeout=settings.openai_timeout_seconds,
        max_retries=settings.openai_max_retries,
    ) as client:
        yield client
