"""The hosted chat-completions kinds: ``openai``, ``google`` and ``openrouter``.

Each speaks the OpenAI chat-completions wire, so each is the ``openai_compatible``
provider pointed at the provider's public endpoint with the configured key as a bearer
token. They differ only by data (a base URL and a chat path), so they share this one
builder rather than a package each. The provider reports the requested model id, the one
a price table knows, not the dated snapshot a hosted API echoes.

Endpoints, from each provider's API reference:

- ``openai``: ``https://api.openai.com`` + ``/v1/chat/completions``
- ``google``: ``https://generativelanguage.googleapis.com`` +
  ``/v1beta/openai/chat/completions`` (Gemini's OpenAI-compatible endpoint)
- ``openrouter``: ``https://openrouter.ai/api`` + ``/v1/chat/completions``
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

import httpx

from techai_webutils.clients.llm.openai_compatible import (
    CHAT_PATH,
    ChatWire,
    OpenAICompatibleLlmProvider,
)
from techai_webutils.core.errors import AppValueError
from techai_webutils.core.types.llm import LlmConfig, LlmKind

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.llm import LLMProvider


@dataclass(frozen=True, slots=True)
class HostedEndpoint:
    """Where a hosted provider takes chat requests."""

    base_url: str
    """The API's base URL, without the chat path."""
    chat_path: str = CHAT_PATH
    """The chat endpoint, relative to ``base_url``."""


HOSTED: MappingProxyType[LlmKind, HostedEndpoint] = MappingProxyType({
    LlmKind.OPENAI: HostedEndpoint("https://api.openai.com"),
    LlmKind.GOOGLE: HostedEndpoint(
        "https://generativelanguage.googleapis.com", "/v1beta/openai/chat/completions"
    ),
    LlmKind.OPENROUTER: HostedEndpoint("https://openrouter.ai/api"),
})
"""Each hosted kind's public endpoint."""


def new_hosted_provider(
    config: LlmConfig, *, transport: httpx.AsyncBaseTransport | None = None
) -> LLMProvider:
    """Build the provider for a hosted kind, calling its public endpoint with the key.

    Args:
        config: A hosted kind, its model id and its key.
        transport: The HTTP transport; ``None`` uses httpx's own (a test passes a mock).

    Returns:
        The provider for ``config.kind``.

    Raises:
        AppValueError: ``config.kind`` is not a hosted kind, or ``config.api_key`` is
            empty.

    """
    endpoint = HOSTED.get(config.kind)
    if endpoint is None:
        msg = f"{config.kind!r} is not a hosted llm kind"
        raise AppValueError(msg)
    if not config.api_key:
        msg = f"{config.kind} llm kind requires an api key, got empty"
        raise AppValueError(msg)
    client = httpx.AsyncClient(
        base_url=endpoint.base_url,
        timeout=config.timeout_seconds,
        headers={"Authorization": f"Bearer {config.api_key}"},
        transport=transport,
    )
    return OpenAICompatibleLlmProvider(
        client,
        config.model,
        stall_timeout_seconds=config.stall_timeout_seconds,
        wire=ChatWire(chat_path=endpoint.chat_path, echo_model=False),
    )
