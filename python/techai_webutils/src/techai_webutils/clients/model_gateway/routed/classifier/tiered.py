"""The ``tiered`` route classifier: a fast student inline, a teacher in the background.

1. **Inline.** The ``distilled`` head when it holds a live artifact for the request's
   embedding model, else the ``embedding`` classifier. Its verdict plans the request.
2. **Prior.** When the inline verdict is below ``threshold`` and the conversation has a
   class hint from an earlier turn's teacher label, the hint's class plans instead (the
   teacher already looked at this conversation).
3. **Teacher trigger.** A verdict below ``threshold``, or one whose top-1 vs top-2
   ``margin`` is thinner than the configured margin, is handed to the teacher
   (``low_confidence``); so is a random ``audit_rate`` share of the confident rest
   (``audit``), drawn from the injected ``draw``. The returned classification carries
   ``teacher_pending``.
4. **The teacher never delays ``classify``.** Jobs go on a bounded queue drained by
   ``max_concurrency`` workers; a full queue drops the job (``dropped``), each call has
   its own timeout (a timeout is one warning line and the outcome ``timeout``), and at
   most ``max_calls_per_minute`` calls start per minute (the rest are dropped). The query
   text lives only in the queued job and goes with it. A job runs, and logs, in the
   trace context of the request that submitted it, so a failure line carries that
   request's ``trace_id`` and ``request_id``.
5. **The label** is written as the conversation's class hint (``RoutePlanCache`` under
   ``ConversationHintKey``, the cache's own TTL) and published to the
   ``RoutingSampleSink`` with the embedding and the prompt version — never the text.

Metrics (``<prefix>`` is the composition root's, ``overlord`` in the Overlord):
``<prefix>_teacher_jobs_total{trigger,outcome}``,
``<prefix>_teacher_disagreement_total{task_class}`` and
``<prefix>_classifier_inline_total{kind}``.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, cast, final

from opentelemetry import context as otel_context

from techai_webutils.core.types.route_classifier import RoutingSample
from techai_webutils.core.types.routing import ConversationHintKey, StickyPlan
from techai_webutils.foundation.logger import get_logger
from techai_webutils.foundation.tracer.propagate import current_trace_id

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from opentelemetry.context import Context

    from techai_webutils.clients.model_gateway.routed.classifier.distilled import (
        DistilledRouteClassifier,
    )
    from techai_webutils.clients.model_gateway.routed.classifier.llm import (
        LlmRouteClassifier,
    )
    from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
    from techai_webutils.core.interfaces.model_gateway import RouteContext
    from techai_webutils.core.interfaces.routing import (
        RouteClassifier,
        RoutePlanCache,
        RoutingSampleSink,
    )
    from techai_webutils.core.types.route_classifier import QueryEmbedding
    from techai_webutils.core.types.routing import Classification

logger = get_logger(__name__)

LOW_CONFIDENCE = "low_confidence"
"""The trigger of a job for a verdict below the threshold or margin."""
AUDIT = "audit"
"""The trigger of a job drawn from the confident verdicts."""

_SYSTEM_DRAW = random.SystemRandom().random
"""The default audit draw: uniform in ``[0, 1)`` from the operating system."""

_WINDOW_S = 60.0
"""The spend cap's window: ``max_calls_per_minute`` calls per this many seconds."""

REPLY_NOT_A_LABEL = "reply is not a label"
"""The ``reason`` a failed teacher job logs when the teacher's reply is no label."""


@dataclass(frozen=True, slots=True)
class TieredSettings:
    """The tiered classifier's knobs (``classifier.tiered``, ``classifier.teacher``)."""

    threshold: float = 0.6
    """Below this inline confidence the teacher labels the request."""
    margin: float = 0.1
    """Below this top-1 vs top-2 gap the teacher labels the request."""
    audit_rate: float = 0.02
    """The share of confident requests the teacher also labels."""
    max_concurrency: int = 2
    """Teacher calls in flight at once."""
    queue_size: int = 100
    """Jobs waiting for a teacher; a job beyond them is dropped."""
    timeout_s: float = 10.0
    """One teacher call's timeout."""
    max_calls_per_minute: int = 60
    """Teacher calls started per minute; the rest are dropped (the spend cap)."""
    metric_prefix: str = "routed"
    """The metric names' prefix."""


@dataclass(frozen=True, slots=True)
class TieredParts:
    """The collaborators a tiered classifier composes."""

    distilled: DistilledRouteClassifier
    """The student."""
    embedding: RouteClassifier
    """The cold-start inline classifier (exemplar kNN)."""
    teacher: LlmRouteClassifier
    """The LLM teacher."""
    hints: RoutePlanCache
    """Keeps each conversation's class hint (under ``ConversationHintKey``)."""
    sink: RoutingSampleSink
    """Receives the teacher's labels as training samples."""


@dataclass(frozen=True, slots=True)
class _Job:
    """One request waiting for the teacher; the text leaves with the job."""

    ctx: RouteContext
    """Whose request (org and conversation)."""
    query: str
    """The text the teacher reads."""
    embedding: QueryEmbedding | None
    """The request's embedding, published with the label."""
    inline: Classification
    """The verdict the request was planned on."""
    trigger: str
    """Why the teacher runs."""
    trace: Context
    """The submitting request's trace context; the job runs and logs in it (a worker
    task otherwise keeps the context of the request that started it)."""


@final
class _Meters:
    """The tiered classifier's counters (none when no metrics provider is bound)."""

    def __init__(self, metrics: MetricsProvider | None, prefix: str) -> None:
        """Create the counters under ``prefix``.

        Args:
            metrics: The metrics provider; ``None`` counts nothing.
            prefix: The metric names' prefix.

        """
        self.jobs: MetricCounter | None = None
        self.disagreement: MetricCounter | None = None
        self.inline: MetricCounter | None = None
        if metrics is not None:
            self.jobs = metrics.counter(
                f"{prefix}_teacher_jobs_total",
                "Teacher jobs by trigger and outcome.",
                ["trigger", "outcome"],
            )
            self.disagreement = metrics.counter(
                f"{prefix}_teacher_disagreement_total",
                "Teacher labels that disagree with the inline verdict, by class.",
                ["task_class"],
            )
            self.inline = metrics.counter(
                f"{prefix}_classifier_inline_total",
                "Inline classifications by classifier kind.",
                ["kind"],
            )

    def job(self, trigger: str, outcome: str) -> None:
        """Count a teacher job's outcome.

        Args:
            trigger: Why the teacher ran.
            outcome: ``labelled``, ``dropped``, ``timeout`` or ``failed``.

        """
        if self.jobs is not None:
            self.jobs.increment(trigger=trigger, outcome=outcome)


@final
class TieredRouteClassifier:
    """Classifies inline with the student and teaches it in the background."""

    def __init__(
        self,
        parts: TieredParts,
        settings: TieredSettings,
        *,
        draw: Callable[[], float] = _SYSTEM_DRAW,
        metrics: MetricsProvider | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind the tiers and their stores, the knobs, the audit draw and the clock.

        Args:
            parts: The student, the cold-start classifier, the teacher, the hint store
                and the sample sink.
            settings: Thresholds, audit rate and the queue's bounds.
            draw: Returns a uniform number in ``[0, 1)`` per confident request; the
                audit runs when it is below ``audit_rate`` (a fixed draw makes a test
                reproducible).
            metrics: Emits the teacher and inline counters; ``None`` emits nothing.
            clock: Monotonic seconds, for the spend cap.

        """
        self._distilled = parts.distilled
        self._embedding = parts.embedding
        self._teacher = parts.teacher
        self._hints = parts.hints
        self._sink = parts.sink
        self._settings = settings
        self._draw = draw
        self._clock = clock
        self._meters = _Meters(metrics, settings.metric_prefix)
        self._queue: asyncio.Queue[_Job] = asyncio.Queue(settings.queue_size)
        self._workers: list[asyncio.Task[None]] = []
        self._started: deque[float] = deque()

    async def classify(
        self,
        ctx: RouteContext,
        query: str,
        *,
        embedding: QueryEmbedding | None = None,
    ) -> Classification:
        """Return the inline verdict (or the conversation's hint) and queue the teacher.

        Args:
            ctx: The request's routing context.
            query: The query.
            embedding: The query embedding the caller computed.

        Returns:
            The verdict that plans the request; ``teacher_pending`` when a teacher job
            was queued for it.

        """
        inline = (
            self._distilled if self._distilled.accepts(embedding) else self._embedding
        )
        verdict = await inline.classify(ctx, query, embedding=embedding)
        if self._meters.inline is not None:
            self._meters.inline.increment(kind=verdict.classifier or "unknown")
        unsure = verdict.confidence < self._settings.threshold or (
            verdict.margin is not None and verdict.margin < self._settings.margin
        )
        planned = await self._prior(ctx, verdict) if unsure else verdict
        if unsure:
            trigger = LOW_CONFIDENCE
        elif self._draw() < self._settings.audit_rate:
            trigger = AUDIT
        else:
            return planned
        queued = self._enqueue(
            _Job(ctx, query, embedding, verdict, trigger, otel_context.get_current())
        )
        return replace(planned, teacher_pending=queued)

    async def warm(self) -> None:
        """Warm the inline tiers (load the student's artifacts, embed the exemplars)."""
        await self._distilled.warm()
        warm = getattr(self._embedding, "warm", None)
        if callable(warm):
            await cast("Callable[[], Awaitable[None]]", warm)()

    async def drain(self) -> None:
        """Wait until every queued teacher job has finished (start-up and tests)."""
        await self._queue.join()

    async def aclose(self) -> None:
        """Stop the teacher workers and the student's registry poll.

        Queued jobs are dropped with their text.
        """
        await self._distilled.aclose()
        for worker in self._workers:
            _ = worker.cancel()
        for worker in self._workers:
            with contextlib.suppress(asyncio.CancelledError):
                await worker
        self._workers.clear()

    async def _prior(self, ctx: RouteContext, verdict: Classification) -> Classification:
        """Return the conversation's hinted class when it beats ``verdict``.

        Args:
            ctx: The request's routing context.
            verdict: The unsure inline verdict.

        Returns:
            ``verdict`` re-pointed at the hinted class, or ``verdict`` unchanged.

        """
        if not ctx.conversation_id:
            return verdict
        hint = await self._hints.get(
            ConversationHintKey(ctx.tenant_id, ctx.conversation_id)
        )
        if hint is None or hint.confidence <= verdict.confidence:
            return verdict
        return replace(verdict, route=hint.route, confidence=hint.confidence)

    def _enqueue(self, job: _Job) -> bool:
        """Queue ``job`` without waiting; a full queue drops it.

        Args:
            job: The teacher job.

        Returns:
            Whether the job was queued.

        """
        if not self._workers:
            self._workers = [
                asyncio.create_task(self._work())
                for _ in range(self._settings.max_concurrency)
            ]
        try:
            self._queue.put_nowait(job)
        except asyncio.QueueFull:
            self._meters.job(job.trigger, "dropped")
            return False
        return True

    async def _work(self) -> None:
        """Run queued teacher jobs until cancelled.

        Each job runs in its submitter's trace context. A teacher call past its timeout
        is one warning line and a ``timeout`` outcome, no traceback; any other failure
        logs its traceback and counts ``failed``. Each line names the job's trigger, its
        request id and its submitter's trace id.
        """
        while True:
            job = await self._queue.get()
            token = otel_context.attach(job.trace)
            try:
                await self._teach(job)
            except TimeoutError:
                logger.warning(
                    "teacher job timed out",
                    timeout_s=self._settings.timeout_s,
                    **_job_fields(job),
                )
                self._meters.job(job.trigger, "timeout")
            except Exception:
                logger.exception("teacher job failed", **_job_fields(job))
                self._meters.job(job.trigger, "failed")
            finally:
                otel_context.detach(token)
                self._queue.task_done()

    def _within_cap(self) -> bool:
        """Return whether one more teacher call fits this minute's spend cap.

        Returns:
            ``True`` (and the call is recorded) when it fits.

        """
        now = self._clock()
        while self._started and now - self._started[0] >= _WINDOW_S:
            _ = self._started.popleft()
        if len(self._started) >= self._settings.max_calls_per_minute:
            return False
        self._started.append(now)
        return True

    async def _teach(self, job: _Job) -> None:
        """Label ``job``, then write the hint and publish the sample.

        Args:
            job: The teacher job.

        """
        if not self._within_cap():
            self._meters.job(job.trigger, "dropped")
            return
        label = await asyncio.wait_for(
            self._teacher.label(job.query), self._settings.timeout_s
        )
        if label is None:
            logger.warning(
                "teacher job failed", reason=REPLY_NOT_A_LABEL, **_job_fields(job)
            )
            self._meters.job(job.trigger, "failed")
            return
        self._meters.job(job.trigger, "labelled")
        if label.route != job.inline.route and self._meters.disagreement is not None:
            self._meters.disagreement.increment(task_class=label.route)
        if job.ctx.conversation_id:
            await self._hints.put(
                ConversationHintKey(job.ctx.tenant_id, job.ctx.conversation_id),
                StickyPlan(route=label.route, confidence=label.confidence),
            )
        if job.embedding is not None:
            await self._sink.publish(
                RoutingSample(
                    org_id=job.ctx.tenant_id,
                    embedding=job.embedding,
                    task_class=label.route,
                    confidence=label.confidence,
                    prompt_version=self._teacher.prompt_version,
                    trigger=job.trigger,
                    complexity=label.complexity,
                    needs=label.requirements.names(),
                    request_id=job.ctx.request_id,
                    contribute=job.ctx.training_contribute,
                )
            )


def _job_fields(job: _Job) -> dict[str, str]:
    """Return the fields every teacher-job log line carries.

    Call it in the job's trace context (``_work`` attaches it), so ``trace_id`` is the
    submitting request's.

    Args:
        job: The teacher job.

    Returns:
        The job's trigger, request id and trace id (``""`` outside a span).

    """
    return {
        "trigger": job.trigger,
        "request_id": job.ctx.request_id,
        "trace_id": current_trace_id(),
    }
