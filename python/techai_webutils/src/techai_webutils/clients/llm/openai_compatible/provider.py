"""OpenAI-compatible LLM provider — any server speaking ``POST /v1/chat/completions``.

vLLM, LiteLLM, llama.cpp's server and OpenAI accept ``{"model", "messages", "temperature",
"max_tokens", "top_p", "stop", "stream"}``. A non-streaming call returns ``{"choices":
[{"message": {"content"}, "finish_reason"}], "usage": {"prompt_tokens",
"completion_tokens"}}``; a streaming one returns server-sent events (``data: {"choices":
[{"delta": {"content"}}]}`` …, then ``data: [DONE]``), with the usage on a last chunk when
``stream_options.include_usage`` is set.

A stream that stops sending for ``stall_timeout_seconds`` raises ``TIMEOUT``: the client's
read timeout bounds one socket read, but a server that keeps the connection open and sends
nothing must not hold a user's answer forever. Takes an injected ``httpx.AsyncClient``
(base_url, timeout and any bearer key already set); the factory owns its lifetime. A
``ChatWire`` names a hosted API's chat path and whether to report the requested model id
instead of the echoed one (the hosted kinds in ``clients.llm.hosted``).
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict, cast, final, override

import httpx

from techai_webutils.clients.llm.sse import sse_payloads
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

CHAT_PATH = "/v1/chat/completions"
"""The OpenAI chat endpoint, relative to the server's base URL."""

_OPERATION = "openai-compatible chat"
"""The call named in coded error messages."""


def _finish_reason(reason: object) -> str:
    """Map OpenAI's ``finish_reason`` to the ``LLMResponse`` vocabulary.

    The result is ``length`` or ``stop``.

    Args:
        reason: OpenAI's ``finish_reason``.

    Returns:
        The ``LLMResponse`` finish reason.

    """
    return "length" if reason == "length" else "stop"


class _WireUsage(TypedDict, total=False):
    """A response or last chunk's token counts."""

    prompt_tokens: int
    """Input tokens."""

    completion_tokens: int
    """Output tokens."""


class _WireText(TypedDict, total=False):
    """A ``message`` or ``delta`` object."""

    content: str | None
    """The text."""


class _WireChoice(TypedDict, total=False):
    """One entry of ``choices``."""

    message: _WireText
    """The whole answer."""

    delta: _WireText
    """One streamed piece."""

    finish_reason: str | None
    """Why generation stopped."""


class _WireBody(TypedDict, total=False):
    """A chat response or stream chunk."""

    model: str
    """The model that served it."""

    usage: _WireUsage | None
    """The token counts."""

    choices: list[_WireChoice]
    """The choices."""


@final
class _Usage:
    """The usage and finish reason a stream accumulates until its end."""

    def __init__(self, model: str, *, echo: bool) -> None:
        """Start with the requested model and no counts.

        Args:
            model: The requested model.
            echo: Whether a chunk's echoed model replaces it.

        """
        self.model = model
        self._echo = echo
        self.input_tokens = 0
        self.output_tokens = 0
        self.finish_reason = "stop"

    def observe(self, chunk: _WireBody) -> None:
        """Record a chunk's usage and finish reason (and echoed model) when it has them.

        Args:
            chunk: One decoded stream chunk.

        """
        if self._echo:
            self.model = str(chunk.get("model") or self.model)
        usage = chunk.get("usage") or _WireUsage()
        if usage:
            self.input_tokens = int(usage.get("prompt_tokens", 0))
            self.output_tokens = int(usage.get("completion_tokens", 0))
        for choice in chunk.get("choices") or []:
            if reason := choice.get("finish_reason"):
                self.finish_reason = _finish_reason(reason)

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


@dataclass(frozen=True, slots=True)
class ChatWire:
    """Where a server takes chat requests and which model id the provider reports."""

    chat_path: str = CHAT_PATH
    """The chat endpoint, relative to the client's base URL."""
    echo_model: bool = True
    """Report the model the server echoes (a self-hosted server's served name); when
    false, report the requested id, the one a price table knows (a hosted API echoes a
    dated snapshot such as ``gpt-4o-2024-08-06`` for ``gpt-4o``)."""


_DEFAULT_WIRE = ChatWire()
"""The wire of a self-hosted server: ``/v1/chat/completions``, echoed model."""


@final
class OpenAICompatibleLlmProvider(NoOpAsyncResource, LLMProvider):
    """``LLMProvider`` over an OpenAI-compatible ``/v1/chat/completions`` server."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        model: str,
        *,
        stall_timeout_seconds: float,
        wire: ChatWire = _DEFAULT_WIRE,
    ) -> None:
        """Bind the client, the default model and the longest silence a stream may keep.

        Args:
            client: An httpx client whose base URL is the server.
            model: The default model.
            stall_timeout_seconds: How long a stream may go without a chunk.
            wire: The chat path and which model id to report; the default suits a
                self-hosted server.

        """
        self._client = client
        self._model = model
        self._stall_timeout = stall_timeout_seconds
        self._wire = wire

    def _payload(
        self, messages: list[LLMMessage], config: LLMConfig | None, *, stream: bool
    ) -> dict[str, object]:
        """Build the chat request body from the messages and the ``LLMConfig``.

        Args:
            messages: The conversation.
            config: Per-call settings; ``None`` uses the defaults.
            stream: Whether to ask for a streamed answer.

        Returns:
            The chat request body from the messages and the ``LLMConfig``.

        """
        cfg = config or LLMConfig()
        payload: dict[str, object] = {
            "model": cfg.model or self._model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens,
            "top_p": cfg.top_p,
            "stream": stream,
        }
        if cfg.stop_sequences:
            payload["stop"] = cfg.stop_sequences
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    @override
    async def complete(
        self, messages: list[LLMMessage], config: LLMConfig | None = None
    ) -> LLMResponse:
        """Generate one completion (a non-streaming chat call).

        A callee raises ``AppError``: ``TIMEOUT``, ``UNAVAILABLE`` (unreachable, 429, 5xx)
        or ``INTERNAL`` (another status, an undecodable body).

        Args:
            messages: The conversation so far, oldest first.
            config: Per-call settings (model, temperature, token limit); ``None`` uses the
                provider's defaults.

        Returns:
            The completion.

        Raises:
            httpx_error_to_app_error: The coded error for a transport failure.

        """
        payload = self._payload(messages, config, stream=False)
        try:
            response = await self._client.post(self._wire.chat_path, json=payload)
            _ = response.raise_for_status()
            body = cast("_WireBody", response.json())
        except (httpx.HTTPError, ValueError) as exc:
            raise httpx_error_to_app_error(exc, _OPERATION) from exc
        choices = body.get("choices") or [_WireChoice()]
        message = choices[0].get("message") or _WireText()
        usage = body.get("usage") or _WireUsage()
        return LLMResponse(
            content=str(message.get("content") or ""),
            model=self._reported(body, payload),
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
            finish_reason=_finish_reason(choices[0].get("finish_reason")),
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
            The stream of text deltas, ending with the usage when the provider reports it.

        """
        return self._stream(self._payload(messages, config, stream=True))

    async def _stream(
        self, payload: dict[str, object]
    ) -> AsyncIterator[str | StreamUsage]:
        """Yield each chunk's delta, then the usage.

        It stops at ``[DONE]`` or the stream's end.

        The response stays open across the yields; the ``finally`` releases it when the
        stream ends, fails, or the consumer closes this generator.

        Args:
            payload: The chat request body.

        Yields:
            Each chunk's delta until ``[DONE]`` (or the stream's end).

        A callee raises ``AppError``: As ``complete``; ``TIMEOUT`` when no line arrives
        within the stall timeout.

        Raises:
            httpx_error_to_app_error: The coded error for a transport failure.

        """
        stack = AsyncExitStack()
        try:
            response = await stack.enter_async_context(
                self._client.stream("POST", self._wire.chat_path, json=payload)
            )
            _ = response.raise_for_status()
        except httpx.HTTPError as exc:
            await stack.aclose()
            raise httpx_error_to_app_error(exc, _OPERATION) from exc
        usage = _Usage(str(payload["model"]), echo=self._wire.echo_model)
        try:
            async for event in sse_payloads(
                response, stall_timeout=self._stall_timeout, operation=_OPERATION
            ):
                chunk = cast("_WireBody", event)
                usage.observe(chunk)
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or _WireText()
                    if text := delta.get("content"):
                        yield str(text)
            yield usage.report()
        finally:
            await stack.aclose()

    def _reported(self, body: _WireBody, payload: dict[str, object]) -> str:
        """Return the model id a response reports: echoed, or the requested one.

        Args:
            body: The decoded response.
            payload: The request body.

        Returns:
            The server's echoed model when the wire echoes, else the requested id.

        """
        echoed = body.get("model") if self._wire.echo_model else None
        return str(echoed or payload["model"])

    @override
    def model_name(self) -> str:
        """Return the default served model.

        Returns:
            The default served model.

        """
        return self._model
