"""Anthropic LLM provider — the Messages API (``POST /v1/messages``), direct, over httpx.

System messages go in the request's ``system`` field and the rest in ``messages``. A
non-streaming answer is ``{"content": [{"type": "text", "text"}], "stop_reason",
"usage": {"input_tokens", "output_tokens"}}``. A streamed one is server-sent events whose
payloads name their ``type``: ``message_start`` (input tokens), ``content_block_delta``
(a ``text_delta``), ``message_delta`` (output tokens, stop reason), ``ping`` and
``error``. The usage is yielded once the stream ends. The provider reports the requested
model id (the one a price table knows), not the dated snapshot the API echoes.

The official SDK was not adopted: it depends on ``docstring-parser``, which overwrites the
``docstring_parser`` module the ``docstring_parser_fork`` under pydoclint (the docstring
gate here and in consumers) installs. The wire facts are the SDK's: the base URL, the key
as a bearer token, and the ``anthropic-version`` it sends. Failures are coded like every
HTTP kind (``httpx_error_to_app_error``); an ``error`` event mid-stream is ``UNAVAILABLE``
when Anthropic names it transient (overloaded, rate-limited, its own failure), else
``INTERNAL``.
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, NoReturn, TypedDict, cast, final, override

import httpx

from techai_webutils.clients.llm.sse import sse_payloads
from techai_webutils.core.errors import AppError, AppValueError, ErrorCode
from techai_webutils.core.interfaces.llm import (
    LLMConfig,
    LLMProvider,
    LLMResponse,
    StreamUsage,
    text_only,
)
from techai_webutils.foundation.lifecycle import NoOpAsyncResource
from techai_webutils.foundation.resilience.http_boundary import httpx_error_to_app_error

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from techai_webutils.core.interfaces.llm import LLMMessage
    from techai_webutils.core.types.llm import LlmConfig

BASE_URL = "https://api.anthropic.com"
"""Anthropic's API base URL."""

MESSAGES_PATH = "/v1/messages"
"""The Messages API, relative to ``BASE_URL``."""

API_VERSION = "2026-10-21"
"""The ``anthropic-version`` header: the API version whose wire this module speaks."""

_OPERATION = "anthropic messages"
"""The call named in coded error messages."""

_TRANSIENT_STREAM_ERRORS = frozenset({
    "overloaded_error",
    "rate_limit_error",
    "api_error",
})
"""The ``error`` event types a retry can succeed after."""


class _WireUsage(TypedDict, total=False):
    """A response's, or a stream event's, token counts."""

    input_tokens: int
    """Input tokens."""

    output_tokens: int
    """Output tokens."""


class _WireBlock(TypedDict, total=False):
    """A content block, or a stream's delta."""

    type: str
    """``text`` (a block) or ``text_delta`` (a delta); other types carry no text."""

    text: str
    """The text."""

    stop_reason: str | None
    """Why generation stopped (a ``message_delta``'s delta)."""


class _WireMessage(TypedDict, total=False):
    """A whole answer, or the ``message`` a ``message_start`` carries."""

    content: list[_WireBlock]
    """The content blocks."""

    stop_reason: str | None
    """Why generation stopped."""

    usage: _WireUsage
    """The token counts."""


class _WireEvent(TypedDict, total=False):
    """One stream payload."""

    type: str
    """The event type."""

    message: _WireMessage
    """``message_start``'s message."""

    delta: _WireBlock
    """``content_block_delta``'s or ``message_delta``'s delta."""

    usage: _WireUsage
    """``message_delta``'s usage."""

    error: _WireBlock
    """``error``'s error (its ``type`` names it)."""


def _finish_reason(reason: object) -> str:
    """Map Anthropic's ``stop_reason`` to the ``LLMResponse`` vocabulary.

    Args:
        reason: Anthropic's ``stop_reason``.

    Returns:
        ``length`` when the answer hit ``max_tokens``, else ``stop``.

    """
    return "length" if reason == "max_tokens" else "stop"


def _raise_stream_error(event: _WireEvent) -> NoReturn:
    """Raise the coded error for an ``error`` event.

    Args:
        event: The ``error`` payload.

    Raises:
        AppError: ``UNAVAILABLE`` for a transient error type, else ``INTERNAL``.

    """
    kind = str((event.get("error") or _WireBlock()).get("type", ""))
    transient = kind in _TRANSIENT_STREAM_ERRORS
    code = ErrorCode.UNAVAILABLE if transient else ErrorCode.INTERNAL
    msg = f"{_OPERATION} stream failed: {kind or 'unknown error'}"
    raise AppError(code, msg)


@final
class _Usage:
    """The usage and finish reason a stream accumulates until its end."""

    def __init__(self, model: str) -> None:
        """Start with the requested model and no counts.

        Args:
            model: The requested model.

        """
        self.model = model
        self.input_tokens = 0
        self.output_tokens = 0
        self.finish_reason = "stop"

    def observe(self, event: _WireEvent) -> str:
        """Record an event's usage and stop reason; return its text, if any.

        Args:
            event: One stream payload.

        Returns:
            The event's text delta, or ``""``.

        """
        kind = event.get("type")
        if kind == "error":
            _raise_stream_error(event)
        if kind == "message_start":
            usage = (event.get("message") or _WireMessage()).get("usage") or _WireUsage()
            self.input_tokens = int(usage.get("input_tokens", 0))
        elif kind == "message_delta":
            usage = event.get("usage") or _WireUsage()
            self.output_tokens = int(usage.get("output_tokens", 0))
            delta = event.get("delta") or _WireBlock()
            self.finish_reason = _finish_reason(delta.get("stop_reason"))
        elif kind == "content_block_delta":
            delta = event.get("delta") or _WireBlock()
            if delta.get("type") == "text_delta":
                return str(delta.get("text", ""))
        return ""

    def report(self) -> StreamUsage:
        """Return the accumulated ``StreamUsage``.

        Returns:
            The accumulated ``StreamUsage``.

        """
        return StreamUsage(
            model=self.model,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            finish_reason=self.finish_reason,
        )


@final
class AnthropicLlmProvider(NoOpAsyncResource, LLMProvider):
    """``LLMProvider`` over Anthropic's Messages API."""

    def __init__(
        self, client: httpx.AsyncClient, model: str, *, stall_timeout_seconds: float
    ) -> None:
        """Bind the client, the default model and the longest silence a stream may keep.

        Args:
            client: An httpx client whose base URL is the API, with the key and version
                headers set.
            model: The default model id.
            stall_timeout_seconds: How long a stream may go without a line.

        """
        self._client = client
        self._model = model
        self._stall_timeout = stall_timeout_seconds

    def _payload(
        self, messages: list[LLMMessage], config: LLMConfig | None, *, stream: bool
    ) -> dict[str, object]:
        """Build the Messages API request body.

        Args:
            messages: The conversation.
            config: Per-call settings; ``None`` uses the defaults.
            stream: Whether to ask for a streamed answer.

        Returns:
            The request body; ``system`` and ``stop_sequences`` only when set.

        """
        cfg = config or LLMConfig()
        payload: dict[str, object] = {
            "model": cfg.model or self._model,
            "messages": [
                {"role": m.role, "content": m.content}
                for m in messages
                if m.role != "system"
            ],
            "max_tokens": cfg.max_tokens,
            "temperature": cfg.temperature,
            "stream": stream,
        }
        if system := "\n\n".join(m.content for m in messages if m.role == "system"):
            payload["system"] = system
        if cfg.stop_sequences:
            payload["stop_sequences"] = cfg.stop_sequences
        return payload

    @override
    async def complete(
        self, messages: list[LLMMessage], config: LLMConfig | None = None
    ) -> LLMResponse:
        """Generate one completion (a non-streaming Messages API call).

        A callee raises ``AppError``: ``TIMEOUT``, ``UNAVAILABLE`` (unreachable, 429, 5xx)
        or ``INTERNAL`` (another status, an undecodable body).

        Args:
            messages: The conversation so far, oldest first.
            config: Per-call settings (model, temperature, token limit); ``None`` uses the
                provider's defaults.

        Returns:
            The completion, reported under the requested model id.

        Raises:
            httpx_error_to_app_error: The coded error for a transport failure.

        """
        payload = self._payload(messages, config, stream=False)
        try:
            response = await self._client.post(MESSAGES_PATH, json=payload)
            _ = response.raise_for_status()
            body = cast("_WireMessage", response.json())
        except (httpx.HTTPError, ValueError) as exc:
            raise httpx_error_to_app_error(exc, _OPERATION) from exc
        usage = body.get("usage") or _WireUsage()
        blocks = body.get("content") or []
        return LLMResponse(
            content="".join(
                str(b.get("text", "")) for b in blocks if b.get("type") == "text"
            ),
            model=str(payload["model"]),
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            finish_reason=_finish_reason(body.get("stop_reason")),
        )

    @override
    async def stream(
        self, messages: list[LLMMessage], config: LLMConfig | None = None
    ) -> AsyncIterator[str]:
        """Stream a completion's text deltas.

        Await it to obtain the iterator, then ``async for``.

        Args:
            messages: The conversation so far, oldest first.
            config: Per-call settings; ``None`` uses the provider's defaults.

        Returns:
            The stream of text deltas.

        """
        return text_only(await self.stream_with_usage(messages, config))

    @override
    async def stream_with_usage(
        self, messages: list[LLMMessage], config: LLMConfig | None = None
    ) -> AsyncIterator[str | StreamUsage]:
        """Stream the text deltas in order, then the usage as a ``StreamUsage``.

        Args:
            messages: The conversation so far, oldest first.
            config: Per-call settings; ``None`` uses the provider's defaults.

        Returns:
            The stream of text deltas, ending with the usage.

        """
        return self._stream(self._payload(messages, config, stream=True))

    async def _stream(
        self, payload: dict[str, object]
    ) -> AsyncIterator[str | StreamUsage]:
        """Yield each text delta, then the usage; release the response at the end.

        Args:
            payload: The request body.

        Yields:
            Each text delta, then the ``StreamUsage``.

        A callee raises ``AppError``: as ``complete``; ``TIMEOUT`` when no line arrives
        within the stall timeout; an ``error`` event as the module describes.

        Raises:
            httpx_error_to_app_error: The coded error for a transport failure.

        """
        stack = AsyncExitStack()
        try:
            response = await stack.enter_async_context(
                self._client.stream("POST", MESSAGES_PATH, json=payload)
            )
            _ = response.raise_for_status()
        except httpx.HTTPError as exc:
            await stack.aclose()
            raise httpx_error_to_app_error(exc, _OPERATION) from exc
        usage = _Usage(str(payload["model"]))
        try:
            async for event in sse_payloads(
                response, stall_timeout=self._stall_timeout, operation=_OPERATION
            ):
                if text := usage.observe(cast("_WireEvent", event)):
                    yield text
            yield usage.report()
        finally:
            await stack.aclose()

    @override
    def model_name(self) -> str:
        """Return the default model id.

        Returns:
            The default model id.

        """
        return self._model


def new_anthropic_provider(
    config: LlmConfig, *, transport: httpx.AsyncBaseTransport | None = None
) -> AnthropicLlmProvider:
    """Build the provider over a client carrying the key and the API version.

    Args:
        config: The model id, key, timeout and stall timeout.
        transport: The HTTP transport; ``None`` uses httpx's own (a test passes a mock).

    Returns:
        The provider.

    Raises:
        AppValueError: ``config.api_key`` is empty.

    """
    if not config.api_key:
        msg = f"{config.kind} llm kind requires an api key, got empty"
        raise AppValueError(msg)
    client = httpx.AsyncClient(
        base_url=BASE_URL,
        timeout=config.timeout_seconds,
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "anthropic-version": API_VERSION,
        },
        transport=transport,
    )
    return AnthropicLlmProvider(
        client, config.model, stall_timeout_seconds=config.stall_timeout_seconds
    )
