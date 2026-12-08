"""Unit tests for the direct-provider LLM kinds: ``anthropic`` and the hosted kinds.

Each provider's public API is the external boundary, reached over httpx; the tests answer
it with ``httpx.MockTransport`` and assert the request each kind sends and how it maps the
answer. No test reaches a network.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

import httpx
import pytest

from techai_webutils.clients.llm.anthropic import new_anthropic_provider
from techai_webutils.clients.llm.anthropic.provider import (
    API_VERSION,
    BASE_URL,
    MESSAGES_PATH,
)
from techai_webutils.clients.llm.builder import LlmConfig, LlmKind, new_llm_from_config
from techai_webutils.clients.llm.hosted import HOSTED, new_hosted_provider
from techai_webutils.clients.model_gateway.routed.catalog import ModelCatalog
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.llm import LLMConfig, LLMMessage, StreamUsage

if TYPE_CHECKING:
    from collections.abc import Callable

    from techai_webutils.core.interfaces.llm import LLMProvider

_KEY = "sk-test-do-not-log"
"""A key the tests look for in reprs and logs."""
_MESSAGES = [
    LLMMessage(role="system", content="be brief"),
    LLMMessage(role="user", content="hi"),
]
_HOSTED_KINDS = (LlmKind.OPENAI, LlmKind.GOOGLE, LlmKind.OPENROUTER)


def _provider(
    kind: LlmKind, handler: Callable[[httpx.Request], httpx.Response]
) -> LLMProvider:
    """Return the ``kind`` provider whose API is ``handler``.

    Args:
        kind: A direct-provider kind.
        handler: Answers each request.

    Returns:
        The provider for model ``m-1`` with key ``_KEY``.

    """
    config = LlmConfig(kind=kind, model="m-1", api_key=_KEY)
    transport = httpx.MockTransport(handler)
    if kind is LlmKind.ANTHROPIC:
        return new_anthropic_provider(config, transport=transport)
    return new_hosted_provider(config, transport=transport)


def _sse(events: list[dict[str, object]], *, named: bool) -> bytes:
    """Encode ``events`` as a server-sent-event body.

    Args:
        events: The payloads.
        named: Precede each ``data:`` line with an ``event:`` line (Anthropic) instead of
            closing with ``[DONE]`` (OpenAI).

    Returns:
        The body.

    """
    lines = [
        (f"event: {e['type']}\n" if named else "") + f"data: {json.dumps(e)}\n\n"
        for e in events
    ]
    return ("".join(lines) + ("" if named else "data: [DONE]\n\n")).encode()


@pytest.mark.asyncio
async def test_anthropic_complete_maps_response_and_usage() -> None:
    """Test that a Messages API answer becomes the exact ``LLMResponse``.

    **Why this test is important:**
      - Cost and the ledger read ``model`` and the token counts; the price table knows
        the requested model id, not the dated snapshot the API echoes.

    **What it tests:**
      - the request goes to ``BASE_URL`` + ``/v1/messages`` with the key as a bearer
        token and ``anthropic-version``, the system message as ``system``, the rest as
        ``messages``, and the call's ``max_tokens``, temperature and stop sequences
      - the answer maps to text ``hello``, model ``m-1`` (requested, not the echoed
        ``m-1-20261101``), 12 input / 7 output tokens, finish reason ``length``
    """
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the request and answer it.

        Args:
            request: The request.

        Returns:
            A Messages API answer.

        """
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "model": "m-1-20261101",
                "content": [{"type": "text", "text": "hello"}],
                "stop_reason": "max_tokens",
                "usage": {"input_tokens": 12, "output_tokens": 7},
            },
        )

    config = LLMConfig(max_tokens=64, temperature=0.5, stop_sequences=["END"])
    response = await _provider(LlmKind.ANTHROPIC, handler).complete(_MESSAGES, config)

    assert (response.content, response.model) == ("hello", "m-1")
    assert (response.input_tokens, response.output_tokens) == (12, 7)
    assert response.finish_reason == "length"
    assert str(seen[0].url) == BASE_URL + MESSAGES_PATH
    assert seen[0].headers["authorization"] == f"Bearer {_KEY}"
    assert seen[0].headers["anthropic-version"] == API_VERSION
    assert json.loads(seen[0].content) == {
        "model": "m-1",
        "system": "be brief",
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 64,
        "temperature": 0.5,
        "stop_sequences": ["END"],
        "stream": False,
    }


@pytest.mark.asyncio
async def test_anthropic_stream_yields_chunks_and_reports_usage_on_close() -> None:
    """Test that a streamed answer yields its text in order, then its usage.

    **Why this test is important:**
      - Anthropic reports input tokens at the start and output tokens at the end; a
        stream that dropped either would bill a streamed answer as free.

    **What it tests:**
      - with a ``ping`` and a non-text delta in between, the text deltas ``Hel``, ``lo``
        arrive in order, then one ``StreamUsage`` with model ``m-1``, 9 input and 3
        output tokens and finish reason ``stop`` (``end_turn``)
    """
    events: list[dict[str, object]] = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 9}}},
        {"type": "ping"},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hel"}},
        {"type": "content_block_delta", "delta": {"type": "input_json_delta"}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "lo"}},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 3},
        },
        {"type": "message_stop"},
    ]
    provider = _provider(
        LlmKind.ANTHROPIC,
        lambda _: httpx.Response(200, content=_sse(events, named=True)),
    )

    items = [item async for item in await provider.stream_with_usage(_MESSAGES)]

    assert items == [
        "Hel",
        "lo",
        StreamUsage(model="m-1", input_tokens=9, output_tokens=3, finish_reason="stop"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "code"),
    [
        ("overloaded_error", ErrorCode.UNAVAILABLE),
        ("invalid_request_error", ErrorCode.INTERNAL),
    ],
)
async def test_anthropic_stream_error_event_is_coded(
    error_type: str, code: ErrorCode
) -> None:
    """Test that an ``error`` event mid-stream fails the stream with a coded error.

    **Why this test is important:**
      - Anthropic reports overload after the stream has opened (HTTP 200); swallowing it
        would end the answer early as if complete.

    **What it tests:**
      - an ``overloaded_error`` event raises ``AppError(UNAVAILABLE)`` (transient), an
        ``invalid_request_error`` raises ``AppError(INTERNAL)``, after the text before it

    Args:
        error_type: The event's error type.
        code: The expected code.

    """
    events: list[dict[str, object]] = [
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "a"}},
        {"type": "error", "error": {"type": error_type, "message": "x"}},
    ]
    provider = _provider(
        LlmKind.ANTHROPIC,
        lambda _: httpx.Response(200, content=_sse(events, named=True)),
    )
    stream = await provider.stream_with_usage(_MESSAGES)
    first = await anext(stream)

    with pytest.raises(AppError) as caught:
        _ = await anext(stream)

    assert first == "a"
    assert caught.value.code is code


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _HOSTED_KINDS)
async def test_hosted_complete_maps_response_and_usage(kind: LlmKind) -> None:
    """Test that each hosted kind calls its provider's public endpoint with the key.

    **Why this test is important:**
      - A wrong base URL or chat path sends every request to a 404; a missing bearer
        key is a 401 on the first live call.

    **What it tests:**
      - the request goes to the kind's ``HOSTED`` base URL + chat path with
        ``Authorization: Bearer <key>``
      - the answer maps to text ``ok``, model ``m-1`` (requested, not the echoed
        ``m-1-2026``), 5 input / 2 output tokens

    Args:
        kind: A hosted kind.

    """
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the request and answer it.

        Args:
            request: The request.

        Returns:
            A chat completion.

        """
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "model": "m-1-2026",
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
            },
        )

    response = await _provider(kind, handler).complete(_MESSAGES)

    endpoint = HOSTED[kind]
    assert str(seen[0].url) == endpoint.base_url + endpoint.chat_path
    assert seen[0].headers["authorization"] == f"Bearer {_KEY}"
    assert (response.content, response.model) == ("ok", "m-1")
    assert (response.input_tokens, response.output_tokens) == (5, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _HOSTED_KINDS)
async def test_hosted_stream_yields_chunks_and_reports_usage_on_close(
    kind: LlmKind,
) -> None:
    """Test that each hosted kind streams its text, then the usage from the last chunk.

    **Why this test is important:**
      - The hosted APIs report usage only on a final chunk when asked; a stream without
        it would be billed as zero tokens.

    **What it tests:**
      - the request asks for ``stream_options.include_usage``
      - ``a``, ``b`` arrive in order, then ``StreamUsage(m-1, 4, 2, stop)``, the
        requested model rather than the echoed one

    Args:
        kind: A hosted kind.

    """
    chunks: list[dict[str, object]] = [
        {"type": "c", "choices": [{"delta": {"content": "a"}}]},
        {"type": "c", "choices": [{"delta": {"content": "b"}, "finish_reason": "stop"}]},
        {
            "type": "c",
            "model": "m-1-2026",
            "choices": [],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2},
        },
    ]
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the stream options and answer with the events.

        Args:
            request: The request.

        Returns:
            The server-sent events.

        """
        asked.append(json.dumps(json.loads(request.content)["stream_options"]))
        return httpx.Response(200, content=_sse(chunks, named=False))

    items = [
        item async for item in await _provider(kind, handler).stream_with_usage(_MESSAGES)
    ]

    assert asked == ['{"include_usage": true}']
    assert items == [
        "a",
        "b",
        StreamUsage(model="m-1", input_tokens=4, output_tokens=2, finish_reason="stop"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [LlmKind.ANTHROPIC, LlmKind.OPENAI])
@pytest.mark.parametrize(
    ("status", "transient"), [(429, True), (500, True), (400, False), (401, False)]
)
async def test_direct_kinds_map_transient_errors(
    kind: LlmKind, status: int, *, transient: bool
) -> None:
    """Test that a direct kind's HTTP failures are coded, transient only when retryable.

    **Why this test is important:**
      - The routed chain fails over only on a transient code; it must move on after a
        429 or 5xx and stop on a bad request or a rejected key.

    **What it tests:**
      - 429 and 500 are transient; 400 and 401 are not (``anthropic``, and ``openai`` for
        the hosted kinds, which share one transport)

    Args:
        kind: A direct-provider kind.
        status: The HTTP status the API answers.
        transient: Whether the coded error is transient.

    """
    provider = _provider(kind, lambda _: httpx.Response(status))

    with pytest.raises(AppError) as caught:
        _ = await provider.complete(_MESSAGES)

    assert caught.value.is_transient is transient


@pytest.mark.parametrize("kind", [LlmKind.ANTHROPIC, *_HOSTED_KINDS])
def test_api_key_is_secret_and_never_logged(
    kind: LlmKind, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that a provider key is required and never shows in a repr or a log line.

    **Why this test is important:**
      - Configs are logged at start-up; a key in a repr is a key in the log store.

    **What it tests:**
      - ``repr`` of a config carrying the key does not contain it
      - building the provider through ``new_llm_from_config`` logs nothing carrying it
      - building without a key raises ``AppError(INVALID_INPUT)``

    Args:
        kind: A direct-provider kind.
        caplog: Captures the log records.

    """
    config = LlmConfig(kind=kind, model="m-1", api_key=_KEY)

    with caplog.at_level(logging.DEBUG):
        _ = new_llm_from_config(config)

    assert _KEY not in repr(config)
    assert _KEY not in caplog.text
    with pytest.raises(AppError) as caught:
        _ = new_llm_from_config(LlmConfig(kind=kind, model="m-1"))
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_catalog_rejects_direct_provider_without_leaves_cloud_boundary() -> None:
    """Test that a direct-provider endpoint must declare that it leaves the cloud.

    **Why this test is important:**
      - The data-policy filter keeps in-cloud tenants off endpoints marked as leaving
        the cloud; a direct-provider endpoint not marked would bypass that policy.

    **What it tests:**
      - an ``openai`` endpoint with ``leaves_cloud_boundary`` unset raises
        ``AppError(INVALID_INPUT)`` naming the endpoint
      - the same endpoint declaring ``leaves_cloud_boundary: true`` parses, carrying it
    """
    endpoint: dict[str, object] = {
        "name": "api",
        "llm": {"kind": "openai", "model": "m-1"},
    }
    raw: dict[str, object] = {
        "openai/m-1": {
            "capabilities": {"context_tokens": 1000, "max_output": 100},
            "quality": 0.8,
            "ttft_ms": 500,
            "endpoints": [endpoint],
        }
    }

    with pytest.raises(AppError) as caught:
        _ = ModelCatalog.from_mapping(raw, priced_ids=None)
    assert caught.value.code is ErrorCode.INVALID_INPUT
    assert "openai/m-1@api" in str(caught.value)

    endpoint["leaves_cloud_boundary"] = True
    refs = ModelCatalog.from_mapping(raw, priced_ids=None).refs
    assert [ref.leaves_cloud_boundary for ref in refs] == [True]
