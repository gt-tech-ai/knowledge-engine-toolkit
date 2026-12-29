"""``EvalSamplingProxy``: grade a fraction of live answers, off the request path.

A transparent ``__getattr__`` proxy over a workflow. Placement (charter §6.3): the
outermost layer of the AI band, inside recovery, so a recovered failure is never graded
and the proxy never sees a half-built answer.

On the wrapped method (``answer`` by default) it:

1. awaits the inner call and returns its result first: the caller never waits on an eval;
2. reads this call's rate from ``EvalSamplingOptions.rate`` (a ``SampleRateProvider``
   given the call's arguments; ``fixed_sample_rate(sample_rate)`` when none is set),
   clamped to ``[0, 1]``, and with that probability schedules one background grade
   (``asyncio.create_task``), unless ``max_inflight`` grades are already running, when the
   sample is dropped and counted. A provider that raises or returns NaN or an infinity
   samples nothing (fails closed), is counted in ``eval_online_rate_errors_total`` and is
   logged ``online eval rate failed`` with its code once per run of failures;
3. in that task, under the span ``eval.online.grade``, asks the injected ``capture`` what
   the call is graded as (``None`` or no org skips it), grades it, records an
   ``OnlineEvalSample`` (tenant labels, trace id and grade; never content) through the
   ``OnlineEvalSink``, moves the pass-rate gauge and publishes one ``eval_results`` fact
   with ``source=online``.

Nothing in the task reaches the caller: an exception is logged with its code and counted
``outcome=error``, and a fact-publish failure is logged and counted. A metrics emission
that raises is logged at warning with its series name and skipped, so it never fails an
answer (a dropped sample is counted on the request path) and never skips the emissions or
the publish after it. At ``sample_rate`` 0.0 with no rate provider (the default a
composition root ships) every attribute is the inner one, unwrapped; with a provider the
method is always wrapped, since the rate can rise at run time.

The grade task is created inside the wrapped call, so it runs in a copy of the caller's
``contextvars`` context: the caller's request scope (a usage scope, a route context)
reaches the grader and its model calls. The proxy keeps a reference to each task until it
ends, and ``drain`` waits for them.

Metrics: ``eval_online_samples_total{outcome}`` (``graded``, ``ungraded``, ``error``,
``dropped_overflow``, ``skipped``), ``eval_online_grades_total{org, passed}``,
``eval_online_fact_errors_total``, ``eval_online_rate_errors_total`` and the gauge
``eval_online_pass_rate`` (an EWMA of graded samples' pass, alpha 0.1). A sample the
grader left ungraded (no reference) is counted ``ungraded``, leaves the EWMA untouched
and publishes no fact.

``eval_online_grades_total`` counts each graded sample once under its capture's org and
``passed`` (``"true"`` or ``"false"``), so a pass rate per org over any window is
``increase(...{passed="true"}) / increase(...)``; the EWMA stays fleet-wide. Ungraded,
skipped, dropped and failed samples are not counted there. It adds one series per org
and outcome; an org that stops grading keeps its series until the process restarts.
"""

from __future__ import annotations

import asyncio
import math
import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast, final

from opentelemetry import trace

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.online_eval import OnlineEvalSample
from techai_webutils.core.types.fact import Fact
from techai_webutils.foundation.logger.logger import get_logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from techai_webutils.core.interfaces.fact_publisher import FactPublisher
    from techai_webutils.core.interfaces.grader import Grader, GradeResult
    from techai_webutils.core.interfaces.metrics import (
        MetricCounter,
        MetricGauge,
        MetricsProvider,
    )
    from techai_webutils.core.interfaces.online_eval import (
        OnlineEvalCapture,
        OnlineEvalSink,
        SampleCapture,
        SampleRateProvider,
    )

EVAL_RESULTS_CUBE = "eval_results"
"""The analytics cube a graded online sample's fact belongs to."""

PASS_RATE_ALPHA = 0.1
"""The weight of the newest graded sample in the ``eval_online_pass_rate`` EWMA."""

_TRACER = trace.get_tracer(__name__)
"""Starts the ``eval.online.grade`` span."""


def _check_rate(rate: float) -> None:
    """Reject a fixed sample rate outside ``[0, 1]`` or NaN.

    Args:
        rate: The fixed rate.

    Raises:
        AppError: ``INVALID_INPUT`` when ``rate`` is NaN or outside ``[0, 1]``.

    """
    if math.isnan(rate) or not 0.0 <= rate <= 1.0:
        msg = f"online eval sample_rate {rate} is outside [0, 1]"
        raise AppError(ErrorCode.INVALID_INPUT, msg)


def fixed_sample_rate(rate: float) -> SampleRateProvider:
    """Return a rate provider that grades ``rate`` of every call, whatever its arguments.

    Args:
        rate: The fraction of calls graded, in ``[0, 1]``.

    Returns:
        The provider.

    """
    _check_rate(rate)

    def provider(_args: tuple[object, ...], _kwargs: dict[str, object]) -> float:
        """Return the fixed rate.

        Args:
            _args: The call's positional arguments (unused).
            _kwargs: The call's keyword arguments (unused).

        Returns:
            The fixed rate.

        """
        return rate

    return provider


@dataclass(frozen=True, kw_only=True)
class EvalSamplingOptions:
    """What ``EvalSamplingProxy`` takes, grouped into one value."""

    grader: Grader
    """Grades each sampled call."""
    sink: OnlineEvalSink
    """Records each graded sample."""
    capture: SampleCapture
    """Maps a sampled call to what it is graded as and whose it is."""
    sample_rate: float = 0.0
    """The fixed fraction of calls graded, in ``[0, 1]``; 0.0 with no ``rate`` passes
    every call through."""
    rate: SampleRateProvider | None = None
    """Returns each call's rate; ``None`` uses ``fixed_sample_rate(sample_rate)``. Set one
    or the other."""
    max_inflight: int = 4
    """How many grades may run at once (at least 1); a sample beyond it is dropped."""
    method: str = "answer"
    """The inner method whose calls are sampled."""
    rng: Callable[[], float] = field(default_factory=lambda: random.SystemRandom().random)
    """Returns a uniform draw in ``[0, 1)`` (injected for tests)."""
    metrics: MetricsProvider | None = None
    """Emits the sample and grade counters and the pass-rate gauge; ``None`` emits
    nothing."""
    facts: FactPublisher | None = None
    """Publishes each graded sample's analytics fact; ``None`` publishes nothing."""

    def __post_init__(self) -> None:
        """Reject a rate outside ``[0, 1]``, two rate sources, or a cap below 1.

        Raises:
            AppError: ``INVALID_INPUT`` for a fixed rate outside ``[0, 1]``, a ``rate``
                provider beside a non-zero ``sample_rate``, or an in-flight cap below 1.

        """
        _check_rate(self.sample_rate)
        if self.rate is not None and self.sample_rate > 0.0:
            msg = "online eval takes a rate provider or a sample_rate, not both"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        if self.max_inflight < 1:
            msg = f"online eval max_inflight must be at least 1, got {self.max_inflight}"
            raise AppError(ErrorCode.INVALID_INPUT, msg)


@final
class EvalSamplingProxy:
    """Returns each answer first, then grades a sampled fraction in the background."""

    def __init__(self, inner: object, options: EvalSamplingOptions) -> None:
        """Wrap ``inner``'s ``options.method``.

        Args:
            inner: The workflow whose answers are sampled.
            options: The settings and collaborators, grouped.

        """
        self._inner = inner
        self._options = options
        self._tasks: set[asyncio.Task[None]] = set()
        self._pass_rate: float | None = None
        self._logger = get_logger("eval_sampling")
        self._samples: MetricCounter | None = None
        self._grades: MetricCounter | None = None
        self._fact_errors: MetricCounter | None = None
        self._gauge: MetricGauge | None = None
        self._rate_errors: MetricCounter | None = None
        self._rate_of = (
            options.rate
            if options.rate is not None
            else fixed_sample_rate(options.sample_rate)
        )
        self._rate_failing = False
        if options.metrics is not None:
            self._samples = options.metrics.counter(
                "eval_online_samples_total",
                "Online eval samples by outcome.",
                ["outcome"],
            )
            self._grades = options.metrics.counter(
                "eval_online_grades_total",
                "Graded online eval samples by organization and whether they passed.",
                ["org", "passed"],
            )
            self._fact_errors = options.metrics.counter(
                "eval_online_fact_errors_total",
                "Online eval facts that failed to publish.",
                [],
            )
            self._gauge = options.metrics.gauge(
                "eval_online_pass_rate",
                "EWMA of graded online samples' pass (alpha 0.1).",
                [],
            )
            self._rate_errors = options.metrics.counter(
                "eval_online_rate_errors_total",
                "Online eval rate reads that failed and sampled nothing.",
                [],
            )

    def __getattr__(self, name: str) -> object:
        """Return the inner attribute, sampled when it is the wrapped method.

        Args:
            name: The attribute.

        Returns:
            The inner attribute, wrapped only when it is the sampled method and either a
            rate provider is set or the fixed rate is above 0.

        """
        attr = cast("object", getattr(self._inner, name))
        if name != self._options.method:
            return attr
        if self._options.rate is None and self._options.sample_rate <= 0.0:
            return attr
        if not callable(attr):
            return attr
        return self._wrap(cast("Callable[..., Awaitable[object]]", attr))

    async def drain(self) -> None:
        """Wait for every running grade to finish (graceful shutdown; tests)."""
        while self._tasks:
            _ = await asyncio.gather(*self._tasks, return_exceptions=True)

    def _wrap(self, attr: Callable[..., Awaitable[object]]) -> object:
        """Wrap the sampled method: answer first, then maybe schedule a grade.

        Args:
            attr: The inner method.

        Returns:
            The wrapped method.

        """

        async def call(*args: object, **kwargs: object) -> object:
            result = await attr(*args, **kwargs)
            if self._options.rng() < self._rate(args, kwargs):
                self._schedule(args, kwargs, result)
            return result

        return call

    def _rate(self, args: tuple[object, ...], kwargs: dict[str, object]) -> float:
        """Return this call's sample rate, clamped to ``[0, 1]``; 0.0 when it fails.

        A provider that raises an ``Exception`` or returns NaN or an infinity is counted
        in ``eval_online_rate_errors_total`` and logged at warning with its code on the
        first failure after a success, so a broken provider cannot flood the log. A
        non-``Exception`` (cancellation) propagates.

        Args:
            args: The call's positional arguments.
            kwargs: The call's keyword arguments.

        Returns:
            The rate to sample this call at.

        """
        try:
            value = float(self._rate_of(args, kwargs))
        except Exception as exc:
            code = exc.code if isinstance(exc, AppError) else ErrorCode.INTERNAL
            if not self._rate_failing:
                self._logger.warning(
                    "online eval rate failed", error_code=str(code), exc_info=True
                )
            return self._rate_failed()
        if not math.isfinite(value):
            if not self._rate_failing:
                self._logger.warning(
                    "online eval rate failed", error_code=str(ErrorCode.INVALID_INPUT)
                )
            return self._rate_failed()
        self._rate_failing = False
        return min(1.0, max(0.0, value))

    def _rate_failed(self) -> float:
        """Count a failed rate read, mark the run of failures, and sample nothing.

        The caller logs the first failure of a run (``_rate_failing`` still false), with
        the traceback when the provider raised.

        Returns:
            0.0, so the call is not sampled.

        """
        self._rate_failing = True
        rate_errors = self._rate_errors
        if rate_errors is not None:
            self._emit("eval_online_rate_errors_total", rate_errors.inc)
        return 0.0

    def _schedule(
        self, args: tuple[object, ...], kwargs: dict[str, object], result: object
    ) -> None:
        """Start one background grade, or drop it when the cap is reached.

        Args:
            args: The call's positional arguments.
            kwargs: The call's keyword arguments.
            result: What the call returned.

        """
        if len(self._tasks) >= self._options.max_inflight:
            self._count("dropped_overflow")
            return
        task = asyncio.create_task(self._grade(args, kwargs, result))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _grade(
        self, args: tuple[object, ...], kwargs: dict[str, object], result: object
    ) -> None:
        """Grade, record and report one sampled call; never raise.

        Args:
            args: The call's positional arguments.
            kwargs: The call's keyword arguments.
            result: What the call returned.

        """
        with _TRACER.start_as_current_span("eval.online.grade"):
            try:
                sample = await self._record(args, kwargs, result)
            except Exception as exc:
                code = exc.code if isinstance(exc, AppError) else ErrorCode.INTERNAL
                self._logger.warning(
                    "online eval grade failed", error_code=str(code), exc_info=True
                )
                self._count("error")
                return
            if sample is None:
                self._count("skipped")
                return
            if not sample.grade.graded:
                self._count("ungraded")
                return
            self._count("graded")
            self._observe(passed=sample.grade.passed)
            self._count_grade(org=sample.org_id, passed=sample.grade.passed)
            self._publish(sample)

    async def _record(
        self, args: tuple[object, ...], kwargs: dict[str, object], result: object
    ) -> OnlineEvalSample | None:
        """Capture, grade and record one sampled call.

        Args:
            args: The call's positional arguments.
            kwargs: The call's keyword arguments.
            result: What the call returned.

        Returns:
            The recorded sample, or ``None`` when the capture skips the call (``None``
            or no org).

        """
        captured = self._options.capture(args, kwargs, result)
        if captured is None or not captured.org_id:
            return None
        grade = await self._options.grader.grade(captured.case, captured.output)
        sample = _sample(captured, grade)
        await self._options.sink.record(sample)
        return sample

    def _count(self, outcome: str) -> None:
        """Count one sample under ``outcome`` (no-op without metrics).

        Args:
            outcome: ``graded``, ``ungraded``, ``error``, ``dropped_overflow`` or
                ``skipped``.

        """
        samples = self._samples
        if samples is not None:
            self._emit("eval_online_samples_total", lambda: samples.inc(outcome=outcome))

    def _count_grade(self, *, org: str, passed: bool) -> None:
        """Count one graded sample under its org and verdict (no-op without metrics).

        Args:
            org: The sample's organization.
            passed: Whether the grade passed.

        """
        grades = self._grades
        if grades is not None:
            label = "true" if passed else "false"
            self._emit(
                "eval_online_grades_total", lambda: grades.inc(org=org, passed=label)
            )

    def _emit(self, metric: str, emission: Callable[[], None]) -> None:
        """Run one metrics emission; log a failure at warning and carry on.

        A metrics provider that raises must never fail an answer or skip the work after
        the emission, and the background task has no caller to see the exception.

        Args:
            metric: The series name, logged on failure.
            emission: The call that emits it.

        """
        try:
            emission()
        except Exception:
            self._logger.warning(
                "online eval metric failed", metric=metric, exc_info=True
            )

    def _observe(self, *, passed: bool) -> None:
        """Move the pass-rate EWMA by one graded sample and set the gauge.

        Args:
            passed: Whether the sample passed.

        """
        value = 1.0 if passed else 0.0
        previous = self._pass_rate
        self._pass_rate = (
            value if previous is None else previous + PASS_RATE_ALPHA * (value - previous)
        )
        gauge, rate = self._gauge, self._pass_rate
        if gauge is not None:
            self._emit("eval_online_pass_rate", lambda: gauge.set(rate))

    def _publish(self, sample: OnlineEvalSample) -> None:
        """Publish ``sample`` as one ``eval_results`` fact; log and count a failure.

        Args:
            sample: The recorded sample.

        """
        if self._options.facts is None:
            return
        grade = sample.grade
        key = sample.request_id or str(uuid.uuid4())
        fact = Fact(
            cube=EVAL_RESULTS_CUBE,
            org_id=sample.org_id,
            ts=datetime.now(UTC),
            dims={
                "source": "online",
                "workspace": sample.workspace_id,
                "model": sample.model,
                "prompt_version": sample.prompt_version,
                "grader": grade.grader,
            },
            measures={"passed": 1.0 if grade.passed else 0.0, "score": grade.score},
            idempotency_key=f"online:{sample.org_id}:{key}:{grade.grader}",
        )
        try:
            self._options.facts.publish([fact])
        except Exception:
            self._logger.warning("online eval fact publish failed", exc_info=True)
            fact_errors = self._fact_errors
            if fact_errors is not None:
                self._emit("eval_online_fact_errors_total", fact_errors.inc)


def _sample(captured: OnlineEvalCapture, grade: GradeResult) -> OnlineEvalSample:
    """Return the record for ``captured``'s grade: tenant labels, trace id and grade.

    Args:
        captured: What the call was graded as and whose it is.
        grade: The grader's verdict.

    Returns:
        The tenant-scoped sample, carrying no content.

    """
    return OnlineEvalSample(
        org_id=captured.org_id,
        workspace_id=captured.workspace_id,
        request_id=captured.request_id,
        model=captured.model,
        prompt_version=captured.prompt_version,
        trace_id=captured.output.trace_id,
        grade=grade,
    )
