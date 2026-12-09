"""Config-selected LLM provider factory (foundation/logger ``NewFromConfig`` pattern).

``LlmConfig.kind`` selects a stub, a local Ollama model, AWS Bedrock, any
OpenAI-compatible ``/v1/chat/completions`` server, or a model provider's public API
directly (``anthropic``, ``openai``, ``google``, ``openrouter``, each keyed by
``LlmConfig.api_key``); the model id is the consumer's choice (there is no built-in
default). Unknown kinds fail loudly. The Bedrock client is imported lazily so the stub
path never loads the AWS SDK.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, cast

import httpx

from techai_webutils.clients.llm.anthropic import new_anthropic_provider
from techai_webutils.clients.llm.hosted import HOSTED, new_hosted_provider
from techai_webutils.clients.llm.openai_compatible import OpenAICompatibleLlmProvider
from techai_webutils.clients.llm.stub import StubLlmProvider
from techai_webutils.core.errors import AppValueError
from techai_webutils.core.types.llm import LlmConfig, LlmKind, LlmThinking

if TYPE_CHECKING:
    from techai_webutils.clients.llm.bedrock import (
        BedrockLlmProvider as _LazyBedrockLlmProvider,
    )
    from techai_webutils.clients.llm.decorators import (
        FallbackLlmProvider as _LazyFallbackLlmProvider,
    )
    from techai_webutils.clients.llm.ollama import (
        OllamaLlmProvider as _LazyOllamaLlmProvider,
    )
    from techai_webutils.core.interfaces.llm import LLMProvider


__all__ = ["LlmConfig", "LlmKind", "LlmThinking", "new_llm_from_config"]
"""``LlmConfig``, ``LlmKind`` and ``LlmThinking`` live in ``core.types.llm`` and are
re-exported here, the factory's home."""

_MODEL_KINDS = frozenset(set(LlmKind) - {LlmKind.STUB})
"""The kinds that need ``LlmConfig.model`` (every kind but the stub)."""


def _build_bedrock(config: LlmConfig) -> LLMProvider:
    """Build the Bedrock provider, with a fallback chain when one is configured.

    Args:
        config: The bedrock settings and the optional fallback model.

    Returns:
        The Bedrock provider, or a fallback pair when ``fallback_model`` is set.

    """
    # Lazy import: keep aiobotocore off the dev/stub path (loaded only in stage/prod).
    bedrock_llm_provider_cls = cast(
        "type[_LazyBedrockLlmProvider]",
        importlib.import_module("techai_webutils.clients.llm.bedrock").BedrockLlmProvider,
    )

    primary = bedrock_llm_provider_cls(
        region=config.region,
        model=config.model,
        endpoint=config.endpoint,
        sampling=config.sampling,
        thinking=config.thinking,
    )
    if not config.fallback_model:
        return primary
    # Wrap with the throttle/5xx fallback chain; the decorator is only loaded here.
    fallback_llm_provider_cls = cast(
        "type[_LazyFallbackLlmProvider]",
        importlib.import_module(
            "techai_webutils.clients.llm.decorators"
        ).FallbackLlmProvider,
    )

    # The fallback shares the primary's request settings: pick one of the same family.
    fallback = bedrock_llm_provider_cls(
        region=config.region,
        model=config.fallback_model,
        endpoint=config.endpoint,
        sampling=config.sampling,
        thinking=config.thinking,
    )
    return fallback_llm_provider_cls(primary, fallback)


def new_llm_from_config(config: LlmConfig) -> LLMProvider:
    """Build the LLMProvider ``config.kind`` names.

    Every kind but the stub requires ``config.model`` (``AppValueError`` when empty):
    there is no built-in default, and a provider with no model would only fail on its
    first request. The direct-provider kinds also require ``config.api_key``.

    Args:
        config: Selects the backend and carries its settings.

    Returns:
        The provider for ``config.kind``.

    Raises:
        AppValueError: ``config.kind`` llm kind requires a model id, got empty; unknown
            llm kind: ``config.kind``. A callee raises it for a direct-provider kind with
            no api key.

    """
    if config.kind is LlmKind.STUB:
        return StubLlmProvider()
    if config.kind in _MODEL_KINDS and not config.model:
        # A provider with no model id defers failure to first invocation, where it
        # surfaces as an opaque Bedrock validation/AccessDenied error or an Ollama "model
        # is required"/404. Fail loudly at construction instead — the same
        # loud-misconfiguration contract as the unknown-kind guard below.
        msg = f"{config.kind} llm kind requires a model id, got empty"
        raise AppValueError(msg)
    if config.kind is LlmKind.OLLAMA:
        # Lazy import: the provider is only built for the local Ollama path. The model
        # must be an Ollama chat model (e.g. "llama3.2") — config sets it.
        ollama_llm_provider_cls = cast(
            "type[_LazyOllamaLlmProvider]",
            importlib.import_module(
                "techai_webutils.clients.llm.ollama"
            ).OllamaLlmProvider,
        )

        client = httpx.AsyncClient(base_url=config.host, timeout=config.timeout_seconds)
        return ollama_llm_provider_cls(client, config.model)
    if config.kind is LlmKind.OPENAI_COMPATIBLE:
        headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
        client = httpx.AsyncClient(
            base_url=config.host, timeout=config.timeout_seconds, headers=headers
        )
        return OpenAICompatibleLlmProvider(
            client, config.model, stall_timeout_seconds=config.stall_timeout_seconds
        )
    if config.kind is LlmKind.BEDROCK:
        return _build_bedrock(config)
    if config.kind is LlmKind.ANTHROPIC:
        return new_anthropic_provider(config)
    if config.kind in HOSTED:
        return new_hosted_provider(config)
    msg = f"unknown llm kind: {config.kind!r}"
    raise AppValueError(msg)
