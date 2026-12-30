"""Unit tests for the ``tiered`` route classifier: inline verdicts and the teacher queue.

The real student (``distilled``), cold-start (``stub``) and teacher (``llm``) classifiers
are composed; only the external boundaries are mocked — the LLM, the artifact registry,
the hint cache, the sample sink and metrics.
"""

from __future__ import annotations

import asyncio
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from opentelemetry.sdk.trace import TracerProvider
from structlog.testing import capture_logs

from techai_webutils.clients.model_gateway.routed.classifier import (
    route_classifier_from_config,
)
from techai_webutils.clients.model_gateway.routed.classifier.distilled import (
    DistilledRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.learned import (
    RouteLearningDependencies,
)
from techai_webutils.clients.model_gateway.routed.classifier.llm import (
    LlmRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.stub import (
    StubRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.tiered import (
    REPLY_NOT_A_LABEL,
    TieredParts,
    TieredRouteClassifier,
    TieredSettings,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.llm import LLMProvider, LLMResponse
from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
from techai_webutils.core.interfaces.model_gateway import RouteContext
from techai_webutils.core.interfaces.routing import RoutePlanCache, RoutingSampleSink
from techai_webutils.core.types.route_classifier import (
    DenseLayer,
    QueryEmbedding,
    RouterArtifact,
    RoutingSample,
)
from techai_webutils.core.types.routing import ConversationHintKey, Route, StickyPlan

_MODEL = "titan-v2"
_QUERY = "secret quarterly numbers for acme"
_EMBEDDING = QueryEmbedding(vector=(1.0, 0.0), model_id=_MODEL)
_CTX = RouteContext(step="generate", tenant_id="org-1", conversation_id="conv-1")
_ROUTES = {
    "extraction": Route("extraction", "m/a", description="Pull fields out of text."),
    "synthesis": Route("synthesis", "m/b", description="Combine sources."),
    "generate": Route("generate", "m/a"),
}
_LABEL = (
    '{"task_class": "synthesis", "complexity": "high", "confidence": 0.9,'
    ' "requirements": {"needs_reasoning": true}}'
)
_HINT_CONFIDENCE = 0.9
_UNSURE = RouterArtifact(
    version="v1",
    embedding_model_id=_MODEL,
    classes=("extraction", "synthesis"),
    class_head=DenseLayer(weights=((0.0, 0.0), (0.0, 0.0)), bias=(0.0, 0.0)),
)


type _Rig = tuple[
    TieredRouteClassifier,
    AsyncMock,
    AsyncMock,
    AsyncMock,
    AsyncMock,
    dict[str, MagicMock],
]
"""The classifier under test, then the boundary mocks a test reads: the teacher LLM's
``complete``, the hint cache's ``get`` and ``put``, the sink's ``publish``, and metric
name → its counter's ``increment``."""


async def _rig(
    settings: TieredSettings,
    *,
    artifact: RouterArtifact | None = _UNSURE,
    reply: AsyncMock | None = None,
    hint: StickyPlan | None = None,
    draw: float = 0.5,
) -> _Rig:
    """Build a tiered classifier over real tiers and mocked boundaries.

    Args:
        settings: The knobs under test.
        artifact: The live artifact the registry holds (``None``: cold start).
        reply: The teacher LLM's ``complete``; default answers the ``synthesis`` label.
        hint: What the hint cache holds for the conversation.
        draw: The audit draw every confident request gets.

    Returns:
        The classifier and its boundary mocks (``_Rig``).

    """
    complete = reply or AsyncMock(
        return_value=LLMResponse(
            content=_LABEL,
            model="m",
            input_tokens=0,
            output_tokens=0,
            finish_reason="stop",
        )
    )
    llm = MagicMock(spec=LLMProvider)
    llm.complete = complete
    source = MagicMock()
    source.load = AsyncMock(side_effect=lambda v: artifact if v == "v1" else None)
    stub = StubRouteClassifier(frozenset({"generate"}), "generate")
    distilled = DistilledRouteClassifier(source, stub, live_version="v1")
    await distilled.refresh()
    get = AsyncMock(return_value=hint)
    put = AsyncMock()
    hints = MagicMock(spec=RoutePlanCache)
    hints.get = get
    hints.put = put
    publish = AsyncMock()
    sink = MagicMock(spec=RoutingSampleSink)
    sink.publish = publish
    counters: dict[str, MagicMock] = {}

    def counter(name: str, _help: str, _labels: list[str] | None = None) -> MagicMock:
        made = MagicMock(spec=MetricCounter)
        made.increment = counters.setdefault(name, MagicMock())
        return made

    metrics = MagicMock(spec=MetricsProvider)
    metrics.counter = MagicMock(side_effect=counter)
    tiered = TieredRouteClassifier(
        TieredParts(
            distilled=distilled,
            embedding=stub,
            teacher=LlmRouteClassifier(_ROUTES, llm, stub),
            hints=hints,
            sink=sink,
        ),
        settings,
        draw=lambda: draw,
        metrics=metrics,
        clock=lambda: 0.0,
    )
    return tiered, complete, get, put, publish, counters


@pytest.mark.asyncio
async def test_low_confidence_queues_the_teacher_and_keeps_its_label() -> None:
    """Test the low-confidence path end to end: pending plan, hint and sample.

    **Why this test is important:**
      - The teacher's labels are how the student improves and how the next turn of an
        ambiguous conversation routes; the query text must never leave the job.

    **What it tests:**
      - an unsure inline verdict plans the request with ``teacher_pending``
      - the label is written as the conversation hint and published as a sample with
        the embedding and prompt version, and no text
      - the job counts ``low_confidence`` / ``labelled`` and the disagreement
    """
    tiered, _, _, put, publish, counters = await _rig(
        TieredSettings(threshold=0.6, audit_rate=0.0)
    )

    planned = await tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING)
    await tiered.drain()
    await tiered.aclose()

    assert (planned.route, planned.teacher_pending) == ("extraction", True)
    put.assert_awaited_once_with(
        ConversationHintKey("org-1", "conv-1"),
        StickyPlan(route="synthesis", confidence=_HINT_CONFIDENCE),
    )
    published = publish.await_args
    assert published is not None
    sample = cast("RoutingSample", published.args[0])
    assert (sample.task_class, sample.embedding, sample.prompt_version) == (
        "synthesis",
        _EMBEDDING,
        "teacher_v1",
    )
    assert (sample.trigger, sample.needs, sample.org_id) == (
        "low_confidence",
        ("reasoning",),
        "org-1",
    )
    assert _QUERY not in repr(sample)
    counters["routed_teacher_jobs_total"].assert_called_once_with(
        trigger="low_confidence", outcome="labelled"
    )
    counters["routed_teacher_disagreement_total"].assert_called_once_with(
        task_class="synthesis"
    )
    counters["routed_classifier_inline_total"].assert_called_once_with(kind="distilled")


@pytest.mark.asyncio
@pytest.mark.parametrize(("rate", "calls"), [(1.0, 1), (0.0, 0)])
async def test_audit_draw_teaches_confident_requests(rate: float, calls: int) -> None:
    """Test that the audit share reaches the teacher even when the student is sure.

    **Why this test is important:**
      - A student that is confidently wrong never falls below the threshold; only the
        audit draw catches it.

    **What it tests:**
      - a confident cold-start verdict (no artifact) is queued as ``audit`` when the
        draw hits, and not at all at rate 0

    Args:
        rate: The audit share.
        calls: How many teacher calls the draw should queue.

    """
    tiered, complete, _, _, _, counters = await _rig(
        TieredSettings(audit_rate=rate), artifact=None
    )

    planned = await tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING)
    await tiered.drain()
    await tiered.aclose()

    assert (planned.route, planned.teacher_pending) == ("generate", calls > 0)
    assert complete.await_count == calls
    if calls:
        counters["routed_teacher_jobs_total"].assert_called_once_with(
            trigger="audit", outcome="labelled"
        )


@pytest.mark.asyncio
async def test_classify_never_waits_for_the_teacher_and_drops_when_full() -> None:
    """Test that a slow teacher never delays ``Route`` and a full queue drops.

    **Why this test is important:**
      - The teacher is a background optimisation; a blocked LLM must not add latency
        to any request, and a backlog must shed load rather than grow.

    **What it tests:**
      - with the teacher blocked, three unsure requests all classify within a second
      - with one worker busy and a one-slot queue, the third is not pending and counts
        ``dropped``
    """
    gate = asyncio.Event()

    async def blocked(*_args: object) -> LLMResponse:
        """Hold the teacher's reply until ``gate`` is set.

        Args:
            *_args: The completion's arguments (unused).

        Returns:
            The teacher's label reply.

        """
        _ = await gate.wait()
        return LLMResponse(
            content=_LABEL,
            model="m",
            input_tokens=0,
            output_tokens=0,
            finish_reason="stop",
        )

    tiered, _, _, _, _, counters = await _rig(
        TieredSettings(max_concurrency=1, queue_size=1, audit_rate=0.0),
        reply=AsyncMock(side_effect=blocked),
    )

    first = await asyncio.wait_for(tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING), 1)
    for _ in range(3):
        await asyncio.sleep(0)
    second = await asyncio.wait_for(
        tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING), 1
    )
    third = await asyncio.wait_for(tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING), 1)
    gate.set()
    await tiered.drain()
    await tiered.aclose()

    assert [r.teacher_pending for r in (first, second, third)] == [True, True, False]
    counters["routed_teacher_jobs_total"].assert_any_call(
        trigger="low_confidence", outcome="dropped"
    )


@pytest.mark.asyncio
async def test_teacher_timeout_logs_a_warning_without_a_traceback() -> None:
    """Test that a slow teacher is one warning line, not a stack trace per job.

    **Why this test is important:**
      - A teacher that times out is an expected, counted outcome; logging its traceback at
        error for every job buries the real failures and makes a slow model look like a
        crash.

    **What it tests:**
      - a teacher call past ``timeout_s`` logs one ``teacher job timed out`` warning with
        the timeout and the trigger and no ``exc_info``, and counts the job ``timeout``
      - the worker keeps draining: the next job still runs
      - any other exception still logs ``teacher job failed`` with its traceback
    """

    async def slow(*_args: object, **_kwargs: object) -> LLMResponse:
        """Answer long after the teacher's timeout.

        Args:
            *_args: The completion's arguments (unused).
            **_kwargs: The completion's keyword arguments (unused).

        Returns:
            A reply the timeout never lets through.

        """
        await asyncio.sleep(1)
        return LLMResponse(
            content=_LABEL,
            model="m",
            input_tokens=0,
            output_tokens=0,
            finish_reason="stop",
        )

    tiered, _, _, _, _, counters = await _rig(
        TieredSettings(max_concurrency=1, timeout_s=0.01, audit_rate=0.0),
        reply=AsyncMock(side_effect=slow),
    )
    with capture_logs() as timed_out:
        _ = await tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING)
        await tiered.drain()
        _ = await tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING)
        await tiered.drain()
    await tiered.aclose()

    broken, _, _, _, _, _ = await _rig(
        TieredSettings(max_concurrency=1, audit_rate=0.0),
        reply=AsyncMock(side_effect=RuntimeError("boom")),
    )
    with capture_logs() as failed:
        _ = await broken.classify(_CTX, _QUERY, embedding=_EMBEDDING)
        await broken.drain()
    await broken.aclose()

    assert [(e["log_level"], e["event"]) for e in timed_out] == [
        ("warning", "teacher job timed out")
    ] * 2
    assert all(
        e["timeout_s"] == pytest.approx(0.01) and e["trigger"] == "low_confidence"
        for e in timed_out
    )
    assert not any("exc_info" in e for e in timed_out)
    assert counters["routed_teacher_jobs_total"].call_args_list[-1].kwargs == {
        "trigger": "low_confidence",
        "outcome": "timeout",
    }
    assert [(e["log_level"], e["event"], e.get("exc_info")) for e in failed] == [
        ("error", "teacher job failed", True)
    ]


@pytest.mark.asyncio
async def test_unsure_verdict_takes_the_conversation_hint_as_prior() -> None:
    """Test that an earlier turn's teacher label plans an unsure later turn.

    **Why this test is important:**
      - Without the prior every turn of an ambiguous conversation would route on a
        coin flip and re-queue the teacher's work.

    **What it tests:**
      - with a 0.9 ``synthesis`` hint, an unsure ``extraction`` verdict plans as
        ``synthesis`` at 0.9
    """
    tiered, _, get, _, _, _ = await _rig(
        TieredSettings(audit_rate=0.0),
        hint=StickyPlan(route="synthesis", confidence=_HINT_CONFIDENCE),
    )

    planned = await tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING)
    await tiered.drain()
    await tiered.aclose()

    assert (planned.route, planned.confidence) == ("synthesis", _HINT_CONFIDENCE)
    get.assert_awaited_once_with(ConversationHintKey("org-1", "conv-1"))


@pytest.mark.asyncio
async def test_spend_cap_drops_calls_beyond_the_minute() -> None:
    """Test that the teacher's per-minute call cap holds.

    **Why this test is important:**
      - The teacher is a paid model; a traffic spike must not multiply its spend.

    **What it tests:**
      - with a cap of one call per minute, two jobs make one call and count one drop
    """
    tiered, complete, _, _, _, counters = await _rig(
        TieredSettings(max_calls_per_minute=1, audit_rate=0.0)
    )

    _ = await tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING)
    _ = await tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING)
    await tiered.drain()
    await tiered.aclose()

    assert complete.await_count == 1
    counters["routed_teacher_jobs_total"].assert_any_call(
        trigger="low_confidence", outcome="dropped"
    )


@pytest.mark.asyncio
async def test_learned_kinds_build_from_config_and_need_their_collaborators() -> None:
    """Test the factory rows for ``distilled``, ``llm`` and ``tiered``.

    **Why this test is important:**
      - The Overlord selects ``tiered`` by config; a kind that builds without its
        registry or teacher would route silently on the stub forever.

    **What it tests:**
      - ``tiered`` with every collaborator builds, warms (loads ``v1``), classifies with
        the student and closes cleanly
      - ``distilled`` without learning collaborators, and ``tiered`` without a hint
        cache, each raise ``INVALID_INPUT``
    """
    source = MagicMock()
    source.load = AsyncMock(side_effect=lambda v: _UNSURE if v == "v1" else None)
    llm = MagicMock(spec=LLMProvider)
    llm.complete = AsyncMock()
    full = RouteLearningDependencies(
        artifacts=source,
        teacher=llm,
        hints=MagicMock(spec=RoutePlanCache),
        samples=MagicMock(spec=RoutingSampleSink),
    )
    raw: dict[str, object] = {
        "kind": "tiered",
        "distilled": {"live": "v1", "refresh_s": 0},
        "teacher": {"audit_rate": 0.0},
        "tiered": {"threshold": 0.0, "margin": 0.0},
    }
    names = frozenset(_ROUTES)

    tiered = route_classifier_from_config(
        raw, route_names=names, default_route="generate", routes=_ROUTES, learning=full
    )
    await cast("TieredRouteClassifier", tiered).warm()
    verdict = await tiered.classify(_CTX, _QUERY, embedding=_EMBEDDING)
    await cast("TieredRouteClassifier", tiered).aclose()
    with pytest.raises(AppError) as no_learning:
        _ = route_classifier_from_config(
            {"kind": "distilled"}, route_names=names, default_route="generate"
        )
    with pytest.raises(AppError) as no_hints:
        _ = route_classifier_from_config(
            raw,
            route_names=names,
            default_route="generate",
            learning=RouteLearningDependencies(artifacts=source, teacher=llm),
        )

    assert (verdict.route, verdict.classifier, verdict.teacher_pending) == (
        "extraction",
        "distilled",
        False,
    )
    assert (no_learning.value.code, no_hints.value.code) == (
        ErrorCode.INVALID_INPUT,
        ErrorCode.INVALID_INPUT,
    )


@pytest.mark.asyncio
async def test_teacher_sample_carries_the_tenant_opt_in_and_request() -> None:
    """Test that the published sample says whether its tenant opted in, and for what.

    **Why this test is important:**
      - The sink drops a teacher sample whose tenant has not opted in; it can only do so
        when the opt-in travels with the sample. The request id joins the label to the
        logged decision the trainer weighs it against.

    **What it tests:**
      - an opted-in context publishes ``contribute=True`` and its ``request_id``
      - the default context publishes ``contribute=False``
    """
    opted_in = RouteContext(
        step="generate",
        tenant_id="org-1",
        conversation_id="conv-1",
        request_id="req-7",
        training_contribute=True,
    )
    samples: list[RoutingSample] = []
    for ctx in (opted_in, _CTX):
        tiered, _, _, _, publish, _ = await _rig(
            TieredSettings(threshold=0.6, audit_rate=0.0)
        )
        _ = await tiered.classify(ctx, _QUERY, embedding=_EMBEDDING)
        await tiered.drain()
        await tiered.aclose()
        published = publish.await_args
        assert published is not None
        samples.append(cast("RoutingSample", published.args[0]))

    assert [(s.contribute, s.request_id) for s in samples] == [
        (True, "req-7"),
        (False, ""),
    ]


_TRACER = TracerProvider().get_tracer("test")
"""A real SDK tracer, so each submitting request has its own valid trace id."""


async def _submit_in_spans(
    tiered: TieredRouteClassifier, request_ids: tuple[str, ...]
) -> list[str]:
    """Classify once per request id, each inside its own span, then drain the teacher.

    Args:
        tiered: The classifier under test.
        request_ids: One request id per submitting request, in order.

    Returns:
        Each submitting span's trace id (32 hex digits), in order.

    """
    trace_ids: list[str] = []
    for request_id in request_ids:
        with _TRACER.start_as_current_span("request") as span:
            trace_ids.append(f"{span.get_span_context().trace_id:032x}")
            ctx = RouteContext(
                step="generate",
                tenant_id="org-1",
                conversation_id="conv-1",
                request_id=request_id,
            )
            _ = await tiered.classify(ctx, _QUERY, embedding=_EMBEDDING)
        await tiered.drain()
    return trace_ids


@pytest.mark.asyncio
async def test_failed_teacher_job_logs_its_submitters_trace() -> None:
    """Test that a failed teacher job logs a warning in its own request's trace.

    **Why this test is important:**
      - A teacher reply that is not a label used to be counted and dropped silently,
        so a broken teacher prompt showed only as a rising ``failed`` count with no
        request to look at. The worker task keeps the context of the request that
        started it, so without carrying each job's own context every line would name
        the first request's trace.

    **What it tests:**
      - two jobs submitted from two spans, each answered with a non-label reply, log
        ``teacher job failed`` at warning with reason ``reply is not a label``, the
        ``low_confidence`` trigger, their own request id and their own submitter's
        trace id, and count ``failed``
      - a teacher that raises logs ``teacher job failed`` with its traceback, the
        request id and its own submitter's trace id the same way
    """
    unlabelled, _, _, _, _, counters = await _rig(
        TieredSettings(max_concurrency=1, audit_rate=0.0),
        reply=AsyncMock(
            return_value=LLMResponse(
                content="not a label",
                model="m",
                input_tokens=0,
                output_tokens=0,
                finish_reason="stop",
            )
        ),
    )
    with capture_logs() as failed:
        traces = await _submit_in_spans(unlabelled, ("req-1", "req-2"))
    await unlabelled.aclose()

    raising, _, _, _, _, _ = await _rig(
        TieredSettings(max_concurrency=1, audit_rate=0.0),
        reply=AsyncMock(side_effect=RuntimeError("boom")),
    )
    with capture_logs() as raised:
        raised_traces = await _submit_in_spans(raising, ("req-3", "req-4"))
    await raising.aclose()

    assert traces[0] != traces[1]
    assert [
        (e["log_level"], e["event"], e["reason"], e["trigger"], e["request_id"])
        for e in failed
    ] == [
        ("warning", "teacher job failed", REPLY_NOT_A_LABEL, "low_confidence", "req-1"),
        ("warning", "teacher job failed", REPLY_NOT_A_LABEL, "low_confidence", "req-2"),
    ]
    assert [e["trace_id"] for e in failed] == traces
    assert counters["routed_teacher_jobs_total"].call_args_list[-1].kwargs == {
        "trigger": "low_confidence",
        "outcome": "failed",
    }
    assert [
        (e["log_level"], e["event"], e.get("exc_info"), e["request_id"]) for e in raised
    ] == [
        ("error", "teacher job failed", True, "req-3"),
        ("error", "teacher job failed", True, "req-4"),
    ]
    assert [e["trace_id"] for e in raised] == raised_traces
