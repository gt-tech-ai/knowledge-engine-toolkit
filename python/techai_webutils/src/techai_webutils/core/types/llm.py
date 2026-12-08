"""LLM provider selection.

The ``Kind`` and ``Config`` an LLM factory builds a provider from.

Plain data in core, so every family that names a provider's configuration (the LLM
factory, a model gateway's catalog) shares one definition without importing another client
family.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class LlmKind(StrEnum):
    """Which LLM provider implementation to build."""

    STUB = "stub"
    """The deterministic echo provider (dev/local; no Bedrock)."""
    OLLAMA = "ollama"
    """The local Ollama generator (dev/local; real answers via the same Ollama that serves
    embeddings)."""
    BEDROCK = "bedrock"
    """The real AWS Bedrock (Anthropic Claude) provider (stage/prod)."""
    OPENAI_COMPATIBLE = "openai_compatible"
    """Any OpenAI-compatible ``/v1/chat/completions`` server (vLLM, LiteLLM, llama.cpp,
    OpenAI) at ``LlmConfig.host``."""
    ANTHROPIC = "anthropic"
    """Anthropic's Messages API, direct, through the ``anthropic`` SDK (the
    ``llm-anthropic`` extra)."""
    OPENAI = "openai"
    """OpenAI's hosted chat completions API, direct."""
    GOOGLE = "google"
    """Google's Gemini API through its OpenAI-compatible chat completions endpoint."""
    OPENROUTER = "openrouter"
    """OpenRouter's chat completions API."""


DIRECT_PROVIDER_KINDS = frozenset({
    LlmKind.ANTHROPIC,
    LlmKind.OPENAI,
    LlmKind.GOOGLE,
    LlmKind.OPENROUTER,
})
"""The kinds that call a model provider's public API directly: each needs
``LlmConfig.api_key``, and the request leaves the cloud account it is sent from."""


class LlmThinking(StrEnum):
    """Whether a Bedrock request sets the model's extended thinking."""

    DEFAULT = "default"
    """Send no thinking setting; the model's own default applies (Claude 5.5 models think
    unless told otherwise)."""
    DISABLED = "disabled"
    """Send ``thinking: {type: disabled}``, so the answer starts without a reasoning
    block (lower latency and cost on short tasks)."""


@dataclass(frozen=True, slots=True)
class LlmConfig:
    """LLM client configuration."""

    kind: LlmKind = LlmKind.STUB
    """Selects the provider implementation."""
    region: str = "us-east-1"
    """AWS region for the Bedrock runtime client (unused by the stub)."""
    endpoint: str | None = None
    """Optional Bedrock endpoint override; ``None`` uses AWS default resolution."""
    model: str = ""
    """Model id to invoke (a Bedrock model or inference-profile id, an Ollama or a served
    model, or a provider's own model id); required by every kind but the stub."""
    fallback_model: str = ""
    """Fallback Bedrock model id; when set on a bedrock provider, throttle/5xx retries
    here. Empty disables the fallback (a bare provider is returned)."""
    host: str = "http://localhost:11434"
    """Server base URL: the Ollama host (``ollama``) or the OpenAI-compatible server
    (``openai_compatible``, without the ``/v1`` path); unused by stub, bedrock and the
    direct-provider kinds, whose public endpoints are fixed."""
    timeout_seconds: float = 300.0
    """Per-request HTTP timeout for every HTTP kind (all but stub and bedrock) — CPU
    generation is slow and httpx defaults to 5s."""
    api_key: str = field(default="", repr=False)
    """The provider key: the bearer key for the ``openai_compatible`` server (empty sends
    none), and required by every direct-provider kind. Set from the secrets layer only;
    kept out of ``repr`` so a logged config never carries it."""
    stall_timeout_seconds: float = 60.0
    """Longest silence a stream from an HTTP kind may keep before it fails with
    ``TIMEOUT``."""
    sampling: bool = True
    """Whether a ``bedrock`` request sends the per-call ``temperature``. ``False`` omits
    it, for models that reject sampling parameters (the Claude 5.5 family). Applies to
    ``model`` and ``fallback_model`` alike, so pick a fallback of the same family."""
    thinking: LlmThinking = LlmThinking.DEFAULT
    """The extended-thinking setting a ``bedrock`` request sends, for ``model`` and
    ``fallback_model`` alike; ``DEFAULT`` sends none."""
