"""Unit tests for ``AiSpanEnricher``: GenAI attributes stamped on the current span.

The enricher opens no span; it stamps the span already current (the step pipeline's span)
with the GenAI semantic attributes, so the OTel span is the only boundary mocked here.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from techai_webutils.clients.decorators.ai_enricher import (
    GEN_AI_PROVIDER_BY_CLASS,
    AiSpanEnricher,
    AiSpanEnricherOptions,
)
from techai_webutils.clients.llm.stub import StubLlmProvider
from techai_webutils.clients.model_gateway.passthrough import PassthroughGateway
from techai_webutils.core.interfaces.llm import (
    LLMConfig,
    LLMMessage,
    LLMProvider,
    LLMResponse,
    StreamUsage,
)
from techai_webutils.core.interfaces.retrieval import RetrievalEngine, RetrievalResult

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

_EXPECTED_EVENTS_COUNT = 4

_SPAN_SOURCE = "techai_webutils.clients.decorators.ai_enricher.trace.get_current_span"
"""Import site of the OTel current-span lookup the enricher stamps."""


def _messages() -> list[LLMMessage]:
    """Return a system + user message pair.

    Returns:
        A system + user message pair.

    """
    return [
        LLMMessage(role="system", content="be brief"),
        LLMMessage(role="user", content="hello"),
    ]


def _attributes(span: MagicMock) -> dict[str, object]:
    """Collect every ``set_attribute(key, value)`` call on the mock span into a dict.

    Args:
        span: The recorded span.

    Returns:
        The attributes by key.

    """
    return {
        cast("str", cast("list[object]", c.args)[0]): cast("list[object]", c.args)[1]
        for c in cast(
            "list[object]", cast("MagicMock", span.set_attribute).call_args_list
        )
    }


def _llm(response: LLMResponse) -> MagicMock:
    """Return a spec-bound ``LLMProvider`` mock.

    Its ``complete`` returns ``response``.

    Args:
        response: What the model answers.

    Returns:
        An ``LLMProvider`` mock.

    """
    inner = MagicMock(spec=LLMProvider)
    inner.complete = AsyncMock(return_value=response)
    return inner


@pytest.mark.asyncio
async def test_ai_span_enricher_stamps_gen_ai_usage_from_llm_response() -> None:
    """Test that ``complete`` stamps the GenAI usage, model and finish reasons.

    Also the operation, the provider and the step.

    **Why this test is important:**
      - The trace explorer and the token panels read these exact attribute names; a
        renamed or missing attribute leaves the AI dashboards empty while the call itself
        succeeds.

    **What it tests:**
      - the inner result is returned unchanged
      - the current span receives exactly ``gen_ai.operation.name`` (``chat``),
        ``gen_ai.provider.name``, ``gen_ai.step``, ``gen_ai.request.model``,
        ``gen_ai.response.model``, ``gen_ai.usage.input_tokens``,
        ``gen_ai.usage.output_tokens`` and ``gen_ai.response.finish_reasons`` (a
        one-item list) with the response's values, so neither the deprecated
        ``gen_ai.system`` nor the singular ``gen_ai.response.finish_reason`` is set
      - no span is opened (no span ``end``)
    """
    response = LLMResponse(
        content="hi",
        model="nova-lite",
        input_tokens=42,
        output_tokens=7,
        finish_reason="stop",
    )
    inner = _llm(response)
    span = MagicMock()
    enricher = cast(
        "LLMProvider",
        cast(
            "object",
            AiSpanEnricher(
                inner,
                options=AiSpanEnricherOptions(step="generate", capture_content=False),
            ),
        ),
    )

    with patch(_SPAN_SOURCE, return_value=span):
        result = await enricher.complete(_messages(), LLMConfig(model="nova-lite"))

    assert result is response
    assert _attributes(span) == {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "unknown",
        "gen_ai.step": "generate",
        "gen_ai.request.model": "nova-lite",
        "gen_ai.response.model": "nova-lite",
        "gen_ai.usage.input_tokens": 42,
        "gen_ai.usage.output_tokens": 7,
        "gen_ai.response.finish_reasons": ["stop"],
    }
    cast("MagicMock", cast("MagicMock", span.end).assert_not_called)()


@pytest.mark.asyncio
async def test_ai_span_enricher_maps_provider_class_to_gen_ai_provider_name() -> None:
    """Test that the provider's class name selects ``gen_ai.provider.name``.

    Other attributes pass through.

    **Why this test is important:**
      - Dashboards split cost and latency by provider; the mapping is keyed by class name
        so a wrapped provider must still report the right provider.

    **What it tests:**
      - ``GEN_AI_PROVIDER_BY_CLASS`` maps the built-in providers exactly
      - wrapping a real ``StubLlmProvider`` stamps ``gen_ai.provider.name == "stub"``
      - an unenriched method (``model_name``) passes through untouched
    """
    span = MagicMock()
    enricher = cast(
        "LLMProvider",
        cast(
            "object",
            AiSpanEnricher(
                StubLlmProvider(),
                options=AiSpanEnricherOptions(step="rewrite", capture_content=False),
            ),
        ),
    )

    with patch(_SPAN_SOURCE, return_value=span):
        _ = await enricher.complete(_messages())

    assert GEN_AI_PROVIDER_BY_CLASS == {
        "BedrockLlmProvider": "aws.bedrock",
        "FallbackLlmProvider": "aws.bedrock",
        "OllamaLlmProvider": "ollama",
        "StubLlmProvider": "stub",
    }
    assert _attributes(span)["gen_ai.provider.name"] == "stub"
    assert enricher.model_name() == "stub-llm"


@pytest.mark.asyncio
async def test_enricher_reports_wrapped_provider_through_gateway() -> None:
    """Test that a gateway reports the provider it wraps.

    **Why this test is important:**
      - The composition root wraps a ``ModelGateway`` in the enricher; keyed by the
        gateway's own class, every call would report ``unknown`` and break the
        per-provider dashboards.

    **What it tests:**
      - enriching a ``PassthroughGateway`` over a ``StubLlmProvider`` stamps
        ``gen_ai.provider.name == "stub"``
    """
    span = MagicMock()
    enricher = cast(
        "LLMProvider",
        cast(
            "object",
            AiSpanEnricher(
                PassthroughGateway(StubLlmProvider()),
                options=AiSpanEnricherOptions(step="generate", capture_content=False),
            ),
        ),
    )

    with patch(_SPAN_SOURCE, return_value=span):
        _ = await enricher.complete(_messages())

    assert _attributes(span)["gen_ai.provider.name"] == "stub"


@pytest.mark.asyncio
async def test_ai_span_enricher_stamps_operation_and_provider_when_the_call_raises() -> (
    None
):
    """Test that a model call that raises still carries its operation and provider.

    **Why this test is important:**
      - A failing model call is the span an operator opens first; without the operation
        and the provider the error cannot be grouped by provider in the trace explorer.

    **What it tests:**
      - when ``complete`` raises, the error propagates unchanged and the span carries
        ``gen_ai.operation.name == "chat"`` and ``gen_ai.provider.name`` (``unknown``
        for the unmapped mock class)
      - when opening ``stream`` raises, the same two attributes are set
      - no usage attribute is stamped on either span
    """
    inner = MagicMock(spec=LLMProvider)
    inner.complete = AsyncMock(side_effect=RuntimeError("model down"))
    inner.stream_with_usage = AsyncMock(side_effect=RuntimeError("model down"))
    complete_span = MagicMock()
    stream_span = MagicMock()
    enricher = cast(
        "LLMProvider",
        cast(
            "object",
            AiSpanEnricher(
                inner,
                options=AiSpanEnricherOptions(step="generate", capture_content=False),
            ),
        ),
    )

    with patch(_SPAN_SOURCE, return_value=complete_span), pytest.raises(RuntimeError):
        _ = await enricher.complete(_messages())
    with patch(_SPAN_SOURCE, return_value=stream_span), pytest.raises(RuntimeError):
        _ = await enricher.stream(_messages())

    for span in (complete_span, stream_span):
        assert _attributes(span) == {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "unknown",
        }


async def _usage_stream(*items: str | StreamUsage) -> AsyncIterator[str | StreamUsage]:
    """Yield the given stream items in order.

    Args:
        *items: The chunks and usage to stream.

    Yields:
        The given stream items in order.

    """
    await asyncio.sleep(0)
    for item in items:
        yield item


@pytest.mark.asyncio
async def test_ai_span_enricher_stream_stamps_usage_at_exhaustion() -> None:
    """Test that ``stream`` re-yields only text.

    Usage is stamped when the ``StreamUsage`` arrives.

    **Why this test is important:**
      - The WS query path streams; usage is known only at the end, and a usage item
        leaking into the text stream would corrupt the answer.

    **What it tests:**
      - the caller sees exactly ``["Hel", "lo"]``
      - the span gets the usage counts, model and finish reason from the terminal
        ``StreamUsage``
      - only the operation and the provider are stamped before the stream is consumed
    """
    usage = StreamUsage(
        model="nova-lite", input_tokens=30, output_tokens=2, finish_reason="end_turn"
    )
    inner = MagicMock(spec=LLMProvider)
    inner.stream_with_usage = AsyncMock(return_value=_usage_stream("Hel", "lo", usage))
    span = MagicMock()
    enricher = cast(
        "LLMProvider",
        cast(
            "object",
            AiSpanEnricher(
                inner,
                options=AiSpanEnricherOptions(step="generate", capture_content=False),
            ),
        ),
    )

    with patch(_SPAN_SOURCE, return_value=span):
        iterator = await enricher.stream(_messages())
        assert set(_attributes(span)) == {
            "gen_ai.operation.name",
            "gen_ai.provider.name",
        }
        tokens = [t async for t in iterator]

    assert tokens == ["Hel", "lo"]
    assert _attributes(span) == {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "unknown",
        "gen_ai.step": "generate",
        "gen_ai.request.model": "nova-lite",
        "gen_ai.response.model": "nova-lite",
        "gen_ai.usage.input_tokens": 30,
        "gen_ai.usage.output_tokens": 2,
        "gen_ai.response.finish_reasons": ["end_turn"],
    }


@pytest.mark.asyncio
async def test_ai_span_enricher_stream_with_usage_keeps_usage_and_stamps() -> None:
    """Test that ``stream_with_usage`` is enriched.

    It still hands the caller its ``StreamUsage``.

    **Why this test is important:**
      - A caller that reads usage itself (cost accounting) calls ``stream_with_usage``
        directly; passing it through unwrapped left those generations off the span,
        metrics and facts.

    **What it tests:**
      - the caller sees exactly ``["Hel", "lo", usage]`` (the usage item is not swallowed)
      - the span gets the requested model from the config and the served model from the
        usage
    """
    usage = StreamUsage(
        model="nova-lite-v1", input_tokens=30, output_tokens=2, finish_reason="end_turn"
    )
    inner = MagicMock(spec=LLMProvider)
    inner.stream_with_usage = AsyncMock(return_value=_usage_stream("Hel", "lo", usage))
    span = MagicMock()
    enricher = cast(
        "LLMProvider",
        cast(
            "object",
            AiSpanEnricher(
                inner,
                options=AiSpanEnricherOptions(step="generate", capture_content=False),
            ),
        ),
    )

    with patch(_SPAN_SOURCE, return_value=span):
        iterator = await enricher.stream_with_usage(
            _messages(), LLMConfig(model="nova-lite")
        )
        items = [t async for t in iterator]

    assert items == ["Hel", "lo", usage]
    assert _attributes(span) == {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "unknown",
        "gen_ai.step": "generate",
        "gen_ai.request.model": "nova-lite",
        "gen_ai.response.model": "nova-lite-v1",
        "gen_ai.usage.input_tokens": 30,
        "gen_ai.usage.output_tokens": 2,
        "gen_ai.response.finish_reasons": ["end_turn"],
    }


@pytest.mark.asyncio
async def test_ai_span_enricher_reports_requested_and_served_model() -> None:
    """Test that ``complete`` stamps the requested and the served model separately.

    **Why this test is important:**
      - A request may name an alias or an inference profile while another model serves it;
        cost and latency must be attributed to the model that ran, not the one asked for.

    **What it tests:**
      - with ``LLMConfig(model="nova-alias")`` and a response from ``nova-lite-v1``,
        ``gen_ai.request.model == "nova-alias"`` and ``gen_ai.response.model ==
        "nova-lite-v1"``
      - with no config, both are the response's model
    """
    response = LLMResponse(
        content="hi",
        model="nova-lite-v1",
        input_tokens=1,
        output_tokens=1,
        finish_reason="stop",
    )
    aliased, plain = MagicMock(), MagicMock()
    enricher = cast(
        "LLMProvider",
        cast(
            "object",
            AiSpanEnricher(
                _llm(response),
                options=AiSpanEnricherOptions(step="generate", capture_content=False),
            ),
        ),
    )

    with patch(_SPAN_SOURCE, return_value=aliased):
        _ = await enricher.complete(_messages(), LLMConfig(model="nova-alias"))
    with patch(_SPAN_SOURCE, return_value=plain):
        _ = await enricher.complete(_messages())

    assert _attributes(aliased)["gen_ai.request.model"] == "nova-alias"
    assert _attributes(aliased)["gen_ai.response.model"] == "nova-lite-v1"
    assert _attributes(plain)["gen_ai.request.model"] == "nova-lite-v1"
    assert _attributes(plain)["gen_ai.response.model"] == "nova-lite-v1"


def _result(i: int) -> RetrievalResult:
    """Return a retrieval result whose document id is ``doc-<i>``.

    Args:
        i: The result's number.

    Returns:
        A retrieval result whose document id is ``doc-<i>``.

    """
    return RetrievalResult(
        document_id=f"doc-{i}",
        document_name=f"d{i}",
        chunk_content="x",
        score=1.0,
        page_number=None,
        metadata={},
    )


@pytest.mark.asyncio
async def test_ai_span_enricher_stamps_retrieval_shape() -> None:
    """Test that ``retrieve`` stamps top_k, the result count and at most 20 document ids.

    **Why this test is important:**
      - Retrieval quality triage needs the requested ``top_k`` and the ids actually
        returned; an unbounded id list would blow the span attribute size limit.

    **What it tests:**
      - 21 results → ``retrieval.result_count == 21`` and exactly the first 20 ids,
        comma-joined
      - ``retrieval.top_k`` is the argument (25) and ``gen_ai.step`` is the configured
        step
      - the inner result list is returned unchanged
    """
    results = [_result(i) for i in range(21)]
    inner = MagicMock(spec=RetrievalEngine)
    inner.retrieve = AsyncMock(return_value=results)
    span = MagicMock()
    enricher = cast(
        "RetrievalEngine",
        cast(
            "object",
            AiSpanEnricher(
                inner,
                options=AiSpanEnricherOptions(step="retrieve", capture_content=False),
            ),
        ),
    )

    with patch(_SPAN_SOURCE, return_value=span):
        got = await enricher.retrieve("q", top_k=25, filters={"org": "o1"})

    assert got is results
    cast("MagicMock", cast("AsyncMock", inner.retrieve).assert_awaited_once_with)(
        "q", top_k=25, filters={"org": "o1"}
    )
    assert _attributes(span) == {
        "gen_ai.step": "retrieve",
        "retrieval.top_k": 25,
        "retrieval.result_count": 21,
        "retrieval.document_ids": ",".join(f"doc-{i}" for i in range(20)),
    }
    assert cast("list[object]", cast("MagicMock", span.set_attribute).call_args_list)[
        0
    ] == call("gen_ai.step", "retrieve")


@pytest.mark.asyncio
async def test_ai_span_enricher_capture_content_false_records_no_text() -> None:
    """Test that ``capture_content=False`` keeps text off the span.

    No prompt or completion text reaches it.

    **Why this test is important:**
      - Prompts and answers carry customer data; content capture is off by default and
        must record nothing at all when off.

    **What it tests:**
      - after ``complete`` and a drained ``stream``, ``add_event`` was never called
    """
    response = LLMResponse(
        content="secret", model="m", input_tokens=1, output_tokens=1, finish_reason="stop"
    )
    inner = _llm(response)
    inner.stream_with_usage = AsyncMock(return_value=_usage_stream("secret"))
    span = MagicMock()
    enricher = cast(
        "LLMProvider",
        cast(
            "object",
            AiSpanEnricher(
                inner,
                options=AiSpanEnricherOptions(step="generate", capture_content=False),
            ),
        ),
    )

    with patch(_SPAN_SOURCE, return_value=span):
        _ = await enricher.complete(_messages())
        _ = [t async for t in await enricher.stream(_messages())]

    cast("MagicMock", cast("MagicMock", span.add_event).assert_not_called)()


@pytest.mark.asyncio
async def test_ai_span_enricher_capture_content_true_redacts_pii() -> None:
    """Test that captured prompt and completion events are PII-redacted.

    They are also capped at 4 KiB.

    **Why this test is important:**
      - Even when an operator turns capture on for debugging, e-mails and tokens must not
        land in the trace store, and one huge prompt must not exceed span size limits.

    **What it tests:**
      - ``complete`` adds ``gen_ai.content.prompt`` with the joined, redacted message
        contents and ``gen_ai.content.completion`` with the redacted completion
      - a streamed completion is captured as the joined text, truncated to exactly 4096
        bytes
    """
    messages = [
        LLMMessage(role="system", content="be brief"),
        LLMMessage(role="user", content="mail bob@x.io"),
    ]
    response = LLMResponse(
        content="reply to bob@x.io",
        model="m",
        input_tokens=1,
        output_tokens=1,
        finish_reason="stop",
    )
    inner = _llm(response)
    inner.stream_with_usage = AsyncMock(
        return_value=_usage_stream("a" * 3000, "b" * 3000)
    )
    span = MagicMock()
    enricher = cast(
        "LLMProvider",
        cast(
            "object",
            AiSpanEnricher(
                inner,
                options=AiSpanEnricherOptions(step="generate", capture_content=True),
            ),
        ),
    )

    with patch(_SPAN_SOURCE, return_value=span):
        _ = await enricher.complete(messages)
        _ = [t async for t in await enricher.stream(messages)]

    events = cast("list[object]", cast("MagicMock", span.add_event).call_args_list)
    assert events[0] == call(
        "gen_ai.content.prompt", {"gen_ai.prompt": "be brief\nmail [REDACTED]"}
    )
    assert events[1] == call(
        "gen_ai.content.completion", {"gen_ai.completion": "reply to [REDACTED]"}
    )
    assert events[2] == call(
        "gen_ai.content.prompt", {"gen_ai.prompt": "be brief\nmail [REDACTED]"}
    )
    assert events[3] == call(
        "gen_ai.content.completion", {"gen_ai.completion": "a" * 3000 + "b" * 1096}
    )
    assert len(events) == _EXPECTED_EVENTS_COUNT


@pytest.mark.asyncio
async def test_ai_span_enricher_enrichment_error_does_not_propagate() -> None:
    """Test that a failure while stamping never fails or alters the wrapped call.

    **Why this test is important:**
      - Observability is best-effort; a broken span exporter or attribute validator must
        never turn a successful generation or retrieval into a user-facing error.

    **What it tests:**
      - with ``set_attribute`` raising, ``complete`` returns the exact inner response,
        ``stream`` yields the exact text and ``retrieve`` returns the exact result list
    """
    response = LLMResponse(
        content="ok", model="m", input_tokens=1, output_tokens=1, finish_reason="stop"
    )
    llm = _llm(response)
    llm.stream_with_usage = AsyncMock(
        return_value=_usage_stream(
            "o",
            "k",
            StreamUsage(model="m", input_tokens=1, output_tokens=1, finish_reason="stop"),
        )
    )
    results = [_result(0)]
    engine = MagicMock(spec=RetrievalEngine)
    engine.retrieve = AsyncMock(return_value=results)
    span = MagicMock()
    cast("MagicMock", span.set_attribute).side_effect = RuntimeError("exporter down")

    llm_enricher = cast(
        "LLMProvider",
        cast(
            "object",
            AiSpanEnricher(
                llm, options=AiSpanEnricherOptions(step="generate", capture_content=True)
            ),
        ),
    )
    engine_enricher = cast(
        "RetrievalEngine",
        cast(
            "object",
            AiSpanEnricher(
                engine,
                options=AiSpanEnricherOptions(step="retrieve", capture_content=False),
            ),
        ),
    )
    with patch(_SPAN_SOURCE, return_value=span):
        got_response = await llm_enricher.complete(_messages())
        tokens = [t async for t in await llm_enricher.stream(_messages())]
        got_results = await engine_enricher.retrieve("q")

    assert got_response is response
    assert tokens == ["o", "k"]
    assert got_results is results
