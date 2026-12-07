from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import SecretStr

from app.agent.llm import LLMConfigurationError, openai_client
from app.config import Settings


def create_settings(api_key: str | None) -> Settings:
    """Create isolated configuration for LLM tests."""

    return Settings(
        _env_file=None,
        DATABASE_URL=("postgresql+psycopg://test:test@localhost:5432/test"),
        FRONTEND_ORIGIN="http://localhost:5173",
        OPENAI_API_KEY=(SecretStr(api_key) if api_key is not None else None),
        OPENAI_MODEL="test-model",
        OPENAI_TIMEOUT_SECONDS=15.0,
        OPENAI_MAX_RETRIES=1,
    )


@pytest.mark.asyncio
async def test_openai_client_uses_configured_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = create_settings("test-api-key")

    client = MagicMock()

    context_manager = MagicMock()
    context_manager.__aenter__ = AsyncMock(return_value=client)
    context_manager.__aexit__ = AsyncMock(return_value=False)

    client_factory = MagicMock(return_value=context_manager)

    monkeypatch.setattr(
        "app.agent.llm.AsyncOpenAI",
        client_factory,
    )

    async with openai_client(settings) as configured_client:
        assert configured_client is client

    client_factory.assert_called_once_with(
        api_key="test-api-key",
        timeout=15.0,
        max_retries=1,
    )

    context_manager.__aenter__.assert_awaited_once()
    context_manager.__aexit__.assert_awaited_once_with(
        None,
        None,
        None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", [None, "", "   "])
async def test_openai_client_rejects_missing_api_key(
    monkeypatch: pytest.MonkeyPatch,
    api_key: str | None,
) -> None:
    settings = create_settings(api_key)

    client_factory = MagicMock()

    monkeypatch.setattr(
        "app.agent.llm.AsyncOpenAI",
        client_factory,
    )

    with pytest.raises(
        LLMConfigurationError,
        match="OPENAI_API_KEY is not configured",
    ):
        async with openai_client(settings):
            pytest.fail("A client must not be created without credentials.")

    client_factory.assert_not_called()


def test_openai_api_key_is_masked_in_settings() -> None:
    settings = create_settings("test-sensitive-api-key")

    assert "test-sensitive-api-key" not in repr(settings)
    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == "test-sensitive-api-key"


@pytest.mark.asyncio
async def test_openai_client_closes_after_execution_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = create_settings("test-api-key")

    context_manager = MagicMock()
    context_manager.__aenter__ = AsyncMock(
        return_value=MagicMock(),
    )
    context_manager.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr(
        "app.agent.llm.AsyncOpenAI",
        MagicMock(return_value=context_manager),
    )

    with pytest.raises(RuntimeError, match="Simulated execution failure"):
        async with openai_client(settings):
            raise RuntimeError("Simulated execution failure")

    context_manager.__aexit__.assert_awaited_once()
