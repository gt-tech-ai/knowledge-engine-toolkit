"""Unit tests for ``EvalSamplingProxy``: online grading off the request path.

Why this test is important:
    The proxy wraps the live query workflow. Whatever it does with a sampled answer
    (grade it, record it, count it, publish a fact) must never delay or fail the answer
    the user is waiting for, and every record it writes must carry its tenant.

What it tests:
    Answer-first ordering, grader and publisher failures contained, the 0.0 passthrough,
    sampling at 1.0, the pass-rate gauge, tenant scoping, the in-flight cap, the one
    analytics fact per graded sample, and the per-org grade counter
    ``eval_online_grades_total{org, passed}`` (graded samples only, and its label set),
    and every raising metrics emission logged and contained, on the request path too.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, ClassVar, cast, final
from unittest.mock import AsyncMock, MagicMock, call, create_autospec

import pytest

from techai_webutils.clients.decorators import eval_sampling
from techai_webutils.clients.decorators.eval_sampling import (
    EvalSamplingOptions,
    EvalSamplingProxy,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.dataset import EvalCase
from techai_webutils.core.interfaces.fact_publisher import FactPublisher
from techai_webutils.core.interfaces.grader import EvalOutput, Grader, GradeResult
from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
from techai_webutils.core.interfaces.online_eval import (
    OnlineEvalCapture,
    OnlineEvalSample,
    OnlineEvalSink,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from techai_webutils.core.types.fact import Fact

_ANSWER = "New hires get 15 days."
"""What the wrapped workflow answers."""

_ANSWER_BOUND_S = 5.0
"""How long a test with a blocked grader lets an answer take before failing (an answer
never waits on a grade)."""

_TWO = 2
"""The number of samples a two-answer test records."""

_THREE = 3
"""The number of samples a three-answer test records."""


@final
class _Workflow:
    """The shape the proxy wraps: an async ``answer`` and a plain attribute."""

    name: ClassVar[str] = "query"
    """A non-callable attribute the proxy passes through."""

    async def answer(self, query: str) -> str:
        """Answer ``query``.

        Args:
            query: The question.

        Returns:
            The answer.

        Raises:
            NotImplementedError: Always; the proxy under test never calls it.

        """
        raise NotImplementedError(query)


def _capture(
    args: tuple[object, ...], _kwargs: Mapping[str, object], result: object
) -> OnlineEvalCapture | None:
    """Grade the call's query and answer under an org chosen by the query.

    Query ``skip`` returns ``None``; ``other?`` is org ``o-2``; ``no-org`` has an empty
    org (so the proxy skips it); every other query is org ``o-1``.

    Args:
        args: The proxied call's positional arguments; the first is the query.
        _kwargs: The proxied call's keyword arguments (unused).
        result: The proxied call's answer.

    Returns:
        The capture, or ``None`` to skip.

    """
    query = cast("str", args[0])
    if query == "skip":
        return None
    org = {"other?": "o-2", "no-org": ""}.get(query, "o-1")
    return OnlineEvalCapture(
        case=EvalCase(id="r-1", inputs={"query": query}, expected={}, metadata={}),
        output=EvalOutput(answer=cast("str", result), citations=(), trace_id="t-1"),
        org_id=org,
        workspace_id="w-1",
        request_id="r-1",
        model="m",
        prompt_version="v1",
    )


def _grade(*, passed: bool) -> GradeResult:
    """Return a grade that passes or fails.

    Args:
        passed: Whether the grade passes.

    Returns:
        The grade.

    """
    return GradeResult("judge", 1.0 if passed else 0.0, passed=passed, rationale="r")


@final
class _Rig:
    """The proxy under test with its mocked collaborators."""

    def __init__(
        self,
        *,
        rate: float = 1.0,
        max_inflight: int = 4,
        grade: GradeResult | Exception | None = None,
    ) -> None:
        """Build the proxy over mocked boundaries.

        Args:
            rate: The sample rate.
            max_inflight: The in-flight cap.
            grade: What the grader returns or raises (a passing grade by default).

        """
        self.inner: MagicMock = cast(
            "MagicMock", create_autospec(_Workflow, instance=True)
        )
        self.answer_call: AsyncMock = cast("AsyncMock", self.inner.answer)
        self.answer_call.return_value = _ANSWER
        self.inner.name = "query"
        self.grader: MagicMock = cast("MagicMock", create_autospec(Grader, instance=True))
        self.grade_call: AsyncMock = cast("AsyncMock", self.grader.grade)
        outcome = grade if grade is not None else _grade(passed=True)
        if isinstance(outcome, Exception):
            self.grade_call.side_effect = outcome
        else:
            self.grade_call.return_value = outcome
        self.sink: MagicMock = cast(
            "MagicMock", create_autospec(OnlineEvalSink, instance=True)
        )
        self.facts: MagicMock = cast(
            "MagicMock", create_autospec(FactPublisher, instance=True)
        )
        self.metrics: MagicMock = cast(
            "MagicMock", create_autospec(MetricsProvider, instance=True)
        )
        self.counters: dict[str, MagicMock] = {}
        cast("MagicMock", self.metrics.counter).side_effect = self._counter
        self.proxy: EvalSamplingProxy = EvalSamplingProxy(
            self.inner,
            EvalSamplingOptions(
                grader=cast("Grader", self.grader),
                sink=cast("OnlineEvalSink", self.sink),
                capture=_capture,
                sample_rate=rate,
                max_inflight=max_inflight,
                rng=lambda: 0.5,
                metrics=cast("MetricsProvider", self.metrics),
                facts=cast("FactPublisher", self.facts),
            ),
        )

    def _counter(
        self, name: str, _help_text: str, _labels: list[str] | None = None
    ) -> MagicMock:
        """Return one counter mock per metric name, so each series is read apart.

        Args:
            name: The counter's metric name.
            _help_text: The counter's help text (unused).
            _labels: The counter's label names (unused).

        Returns:
            The counter mock registered under ``name``.

        """
        return self.counters.setdefault(
            name, cast("MagicMock", create_autospec(MetricCounter, instance=True))
        )

    @property
    def workflow(self) -> _Workflow:
        """The proxy, seen as the workflow it wraps."""
        return cast("_Workflow", cast("object", self.proxy))

    async def answer(self, query: str = "pto?") -> str:
        """Call ``answer`` through the proxy.

        Args:
            query: The question to ask.

        Returns:
            The answer.

        """
        return await self.workflow.answer(query)

    def counted(self, outcome: str) -> int:
        """Return how many samples were counted under ``outcome``.

        Args:
            outcome: The sample outcome label to read.

        Returns:
            The number of ``eval_online_samples_total`` increments for ``outcome``.

        """
        counter = self.counters["eval_online_samples_total"]
        calls = cast("list[object]", cast("MagicMock", counter.inc).call_args_list)
        return calls.count(call(outcome=outcome))

    def grades(self) -> list[object]:
        """Return the increments of the per-org grade counter.

        Returns:
            The ``eval_online_grades_total`` ``inc`` calls, in order; ``[]`` when the
            counter was never registered.

        """
        counter = self.counters.get("eval_online_grades_total")
        if counter is None:
            return []
        return cast("list[object]", cast("MagicMock", counter.inc).call_args_list)

    def recorded(self) -> list[OnlineEvalSample]:
        """Return the samples the sink received.

        Returns:
            The recorded samples, in order.

        """
        record = cast("AsyncMock", self.sink.record)
        calls = cast(
            "list[tuple[tuple[OnlineEvalSample], object]]", record.await_args_list
        )
        return [args[0] for args, _ in calls]


@pytest.mark.asyncio
async def test_answer_returned_before_eval_task_completes() -> None:
    """The caller has the answer while its grade is still running.

    Why this test is important:
        The user must never wait on an eval; a grade awaited inline would add a judge
        model's latency to every sampled query.

    What it tests:
        With the grader blocked on an event, ``answer`` returns the inner answer (within
        a bound, so an inline grade fails instead of hanging) and nothing is recorded;
        releasing the grader and draining records one sample.
    """
    rig = _Rig()
    release = asyncio.Event()

    async def blocked(_case: EvalCase, _output: EvalOutput) -> GradeResult:
        """Hold the grade until ``release`` is set, then pass.

        Args:
            _case: The eval case (unused).
            _output: The graded output (unused).

        Returns:
            A passing grade.

        """
        _ = await release.wait()
        return _grade(passed=True)

    rig.grade_call.side_effect = blocked

    async with asyncio.timeout(_ANSWER_BOUND_S):
        assert await rig.answer() == _ANSWER
    assert rig.recorded() == []

    release.set()
    await rig.proxy.drain()
    assert len(rig.recorded()) == 1


@pytest.mark.asyncio
async def test_raising_grader_does_not_propagate_to_answer() -> None:
    """A grader that raises costs its sample, never the answer.

    Why this test is important:
        A judge outage or a malformed case must not turn into a failed live query.

    What it tests:
        A grader raising ``AppError(UNAVAILABLE)`` leaves ``answer`` returning the inner
        answer; nothing is recorded and the sample is counted ``outcome=error``.
    """
    rig = _Rig(grade=AppError(ErrorCode.UNAVAILABLE, "judge down"))

    assert await rig.answer() == _ANSWER
    await rig.proxy.drain()

    assert rig.recorded() == []
    assert rig.counted("error") == 1


@pytest.mark.asyncio
async def test_sample_rate_zero_is_passthrough() -> None:
    """At rate 0.0 the proxy hands back the inner attributes themselves.

    Why this test is important:
        0.0 is the shipped default: the wrapped graph must behave exactly as the
        unwrapped one, with no extra work per query.

    What it tests:
        ``answer`` and a plain attribute are the inner objects (``is``), and an answer
        grades nothing and counts no grade; the grade counter is registered exactly when
        the sample counter is.
    """
    rig = _Rig(rate=0.0)

    assert rig.workflow.answer is rig.answer_call
    assert rig.workflow.name == "query"
    assert await rig.answer() == _ANSWER
    await rig.proxy.drain()
    rig.grade_call.assert_not_awaited()
    assert rig.grades() == []
    assert "eval_online_grades_total" in rig.counters
    assert "eval_online_samples_total" in rig.counters


@pytest.mark.asyncio
async def test_sample_rate_one_enqueues_grade() -> None:
    """At rate 1.0 every answer is graded once.

    Why this test is important:
        Rate is the operator's one dial; a sampled call that never grades would show an
        empty dashboard while costing nothing, hiding the misconfiguration.

    What it tests:
        Two answers grade two cases built by the capture (the query, the answer) and
        record two samples counted ``outcome=graded``; a call the capture skips is
        counted ``outcome=skipped`` and grades nothing.
    """
    rig = _Rig()

    _ = await rig.answer("a?")
    _ = await rig.answer("b?")
    _ = await rig.answer("skip")
    await rig.proxy.drain()

    cases = [cast("EvalCase", c.args[0]) for c in rig.grade_call.await_args_list]
    assert [c.inputs["query"] for c in cases] == ["a?", "b?"]
    assert len(rig.recorded()) == _TWO
    assert rig.counted("graded") == _TWO
    assert rig.counted("skipped") == 1


@pytest.mark.asyncio
async def test_online_report_updates_pass_rate_gauge() -> None:
    """The pass-rate gauge tracks graded samples as an EWMA (alpha 0.1).

    Why this test is important:
        The gauge seeds the drift dashboard; it must move with the grades, smoothly.

    What it tests:
        A passing grade sets the gauge to 1.0; a failing one then moves it to 0.9.
    """
    rig = _Rig()
    gauge = cast("MagicMock", cast("MagicMock", rig.metrics.gauge).return_value)

    _ = await rig.answer()
    await rig.proxy.drain()
    rig.grade_call.return_value = _grade(passed=False)
    _ = await rig.answer()
    await rig.proxy.drain()

    calls = cast(
        "list[tuple[tuple[float], object]]", cast("MagicMock", gauge.set).call_args_list
    )
    values = [args[0] for args, _ in calls]
    assert values == [pytest.approx(1.0), pytest.approx(0.9)]


@pytest.mark.asyncio
async def test_sampled_record_is_tenant_scoped() -> None:
    """The recorded sample carries the call's tenant and trace.

    Why this test is important:
        Samples land in a multi-tenant store; one without its org would be readable by
        no one or, worse, by the wrong org.

    What it tests:
        The sample carries the capture's org, workspace, request, model, prompt version
        and trace id, and the grader's verdict.
    """
    rig = _Rig()

    _ = await rig.answer()
    await rig.proxy.drain()

    [sample] = rig.recorded()
    assert (sample.org_id, sample.workspace_id, sample.request_id) == (
        "o-1",
        "w-1",
        "r-1",
    )
    assert (sample.model, sample.prompt_version, sample.trace_id) == ("m", "v1", "t-1")
    assert sample.grade == _grade(passed=True)


@pytest.mark.asyncio
async def test_overflow_is_dropped_and_counted() -> None:
    """Samples beyond the in-flight cap are dropped, not queued.

    Why this test is important:
        A slow judge must not grow an unbounded backlog of grading tasks in the
        serving process.

    What it tests:
        With ``max_inflight=1`` and the first grade blocked, a second answer is still
        returned, its sample is counted ``outcome=dropped_overflow`` and only one case is
        graded; only the released first sample counts as a grade.
    """
    rig = _Rig(max_inflight=1)
    release = asyncio.Event()

    async def blocked(_case: EvalCase, _output: EvalOutput) -> GradeResult:
        """Hold the grade until ``release`` is set, then pass.

        Args:
            _case: The eval case (unused).
            _output: The graded output (unused).

        Returns:
            A passing grade.

        """
        _ = await release.wait()
        return _grade(passed=True)

    rig.grade_call.side_effect = blocked

    async with asyncio.timeout(_ANSWER_BOUND_S):
        _ = await rig.answer()
        assert await rig.answer() == _ANSWER
    release.set()
    await rig.proxy.drain()

    assert rig.grade_call.await_count == 1
    assert rig.counted("dropped_overflow") == 1
    assert rig.grades() == [call(org="o-1", passed="true")]


@pytest.mark.asyncio
async def test_graded_sample_emits_one_online_fact() -> None:
    """A graded sample publishes one ``eval_results`` fact; a failure is contained.

    Why this test is important:
        The fact feeds the offline-vs-online trend and the model scorecard; a publisher
        error must not cost the sample's record or the answer.

    What it tests:
        A graded sample publishes one fact (``source=online``, the model and prompt
        version, ``passed`` and ``score``); an unsampled call publishes none; a
        publisher that raises still leaves the answer returned and the sample recorded.
    """
    rig = _Rig()
    publish = cast("MagicMock", rig.facts.publish)

    _ = await rig.answer()
    await rig.proxy.drain()

    [[fact]] = [cast("list[Fact]", c.args[0]) for c in publish.call_args_list]
    assert (fact.cube, fact.org_id) == ("eval_results", "o-1")
    assert fact.dims["source"] == "online"
    assert (fact.dims["model"], fact.dims["prompt_version"]) == ("m", "v1")
    assert dict(fact.measures) == {"passed": 1.0, "score": 1.0}

    quiet = _Rig(rate=0.0)
    _ = await quiet.answer()
    cast("MagicMock", quiet.facts.publish).assert_not_called()

    publish.side_effect = RuntimeError("bus down")
    assert await rig.answer() == _ANSWER
    await rig.proxy.drain()
    assert len(rig.recorded()) == _TWO


@pytest.mark.parametrize(
    ("rate", "inflight"), [(-0.1, 1), (1.5, 1), (float("nan"), 1), (0.5, 0)]
)
def test_options_reject_an_invalid_rate_or_cap(rate: float, inflight: int) -> None:
    """A sample rate outside [0, 1] or an in-flight cap below 1 fails loudly.

    Why this test is important:
        A mistyped rate must not silently sample every query (judge spend) or none.

    What it tests:
        Each invalid value raises ``AppError(INVALID_INPUT)``.

    Args:
        rate: The sample rate to try.
        inflight: The in-flight cap to try.

    """
    grader = cast("Grader", create_autospec(Grader, instance=True))
    sink = cast("OnlineEvalSink", create_autospec(OnlineEvalSink, instance=True))
    with pytest.raises(AppError) as caught:
        _ = EvalSamplingOptions(
            grader=grader,
            sink=sink,
            capture=_capture,
            sample_rate=rate,
            max_inflight=inflight,
        )
    assert caught.value.code is ErrorCode.INVALID_INPUT


@pytest.mark.asyncio
async def test_ungraded_sample_is_counted_and_leaves_the_pass_rate_alone() -> None:
    """A sample the grader left ungraded moves no gauge and publishes no fact.

    Why this test is important:
        A grade of 0.0 for a call nobody could grade would drag the pass-rate EWMA and
        read as a live regression.

    What it tests:
        A passing sample then an ungraded one: the gauge was set once (1.0), the second
        is counted ``outcome=ungraded`` (not ``graded``), and one fact was published.
    """
    rig = _Rig()
    gauge = cast("MagicMock", cast("MagicMock", rig.metrics.gauge).return_value)

    _ = await rig.answer()
    await rig.proxy.drain()
    rig.grade_call.return_value = GradeResult.abstain("judge", "no reference")
    _ = await rig.answer()
    await rig.proxy.drain()

    assert cast("MagicMock", gauge.set).call_count == 1
    assert (rig.counted("graded"), rig.counted("ungraded")) == (1, 1)
    assert cast("MagicMock", rig.facts.publish).call_count == 1


@pytest.mark.asyncio
async def test_graded_samples_count_one_grade_under_their_org() -> None:
    """Each graded sample counts one grade under its own org and verdict.

    Why this test is important:
        A fleet-wide EWMA cannot say which organization's quality fell; the per-org
        counter is what a per-org pass rate (passing grades over all grades) is
        computed from.

    What it tests:
        Passing answers for orgs ``o-1`` and ``o-2``, then a failing one for ``o-1``,
        count ``{org="o-1", passed="true"}``, ``{org="o-2", passed="true"}`` and
        ``{org="o-1", passed="false"}`` once each, while the pass-rate gauge is still
        set per grade and all three count ``graded``.
    """
    rig = _Rig()
    gauge = cast("MagicMock", cast("MagicMock", rig.metrics.gauge).return_value)

    _ = await rig.answer("a?")
    _ = await rig.answer("other?")
    await rig.proxy.drain()
    rig.grade_call.return_value = _grade(passed=False)
    _ = await rig.answer("a?")
    await rig.proxy.drain()

    assert rig.grades() == [
        call(org="o-1", passed="true"),
        call(org="o-2", passed="true"),
        call(org="o-1", passed="false"),
    ]
    assert cast("MagicMock", gauge.set).call_count == _THREE
    assert rig.counted("graded") == _THREE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("grade", "query", "outcome"),
    [
        pytest.param(
            GradeResult.abstain("judge", "no reference"),
            "pto?",
            "ungraded",
            id="ungraded",
        ),
        pytest.param(None, "skip", "skipped", id="skipped"),
        pytest.param(None, "no-org", "skipped", id="no-org"),
        pytest.param(
            AppError(ErrorCode.UNAVAILABLE, "judge down"), "pto?", "error", id="error"
        ),
    ],
)
async def test_only_graded_samples_count_as_grades(
    grade: GradeResult | Exception | None, query: str, outcome: str
) -> None:
    """A sample that was not graded counts no grade.

    Why this test is important:
        A skipped, ungraded or failed sample counted as a grade would move a per-org
        pass rate with no verdict behind it.

    What it tests:
        Each non-graded path leaves the grade counter untouched and counts its sample
        under its outcome exactly once, as before.

    Args:
        grade: What the grader returns or raises (``None``: a passing grade).
        query: The question asked.
        outcome: The ``eval_online_samples_total`` outcome the sample counts under.

    """
    rig = _Rig(grade=grade)

    _ = await rig.answer(query)
    await rig.proxy.drain()

    assert rig.grades() == []
    assert rig.counted(outcome) == 1


def _emission(rig: _Rig, metric: str) -> MagicMock:
    """Return the mock method that emits ``metric`` in ``rig``.

    Args:
        rig: The rig whose metrics are read.
        metric: The series name.

    Returns:
        The counter's ``inc`` or the pass-rate gauge's ``set``.

    """
    if metric == "eval_online_pass_rate":
        gauge = cast("MagicMock", cast("MagicMock", rig.metrics.gauge).return_value)
        return cast("MagicMock", gauge.set)
    return cast("MagicMock", rig.counters[metric].inc)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metric",
    ["eval_online_grades_total", "eval_online_samples_total", "eval_online_pass_rate"],
)
async def test_raising_metric_is_logged_and_contained(
    monkeypatch: pytest.MonkeyPatch, metric: str
) -> None:
    """A metrics emission that raises costs that emission, nothing else.

    Why this test is important:
        The grade runs in a fire-and-forget task; a metrics failure there would reach
        no caller and no log, and would skip the emissions and the fact publish after
        it.

    What it tests:
        With one series' emission raising, the answer is returned, every other
        emission and the fact publisher still run once, and one warning names the
        failing series.

    Args:
        monkeypatch: Swaps the module's logger factory for a mock before the proxy is
            built.
        metric: The series whose emission raises.

    """
    logger = MagicMock()
    monkeypatch.setattr(eval_sampling, "get_logger", lambda _name: logger)
    rig = _Rig()
    _emission(rig, metric).side_effect = RuntimeError("registry down")

    assert await rig.answer() == _ANSWER
    await rig.proxy.drain()

    assert rig.counted("graded") == 1
    assert rig.grades() == [call(org="o-1", passed="true")]
    assert _emission(rig, "eval_online_pass_rate").call_count == 1
    assert cast("MagicMock", rig.facts.publish).call_count == 1
    cast("MagicMock", logger.warning).assert_called_once_with(
        "online eval metric failed", metric=metric, exc_info=True
    )


@pytest.mark.asyncio
async def test_raising_sample_counter_never_fails_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A raising sample counter on the request path still returns the answer.

    Why this test is important:
        A dropped sample is counted inside the caller's ``answer``, before it returns;
        a metrics failure there would fail a live query the eval was meant to watch.

    What it tests:
        With ``max_inflight=1``, the first grade blocked and the sample counter raising,
        the second answer is returned and the failure is logged naming
        ``eval_online_samples_total``.

    Args:
        monkeypatch: Swaps the module's logger factory for a mock before the proxy is
            built.

    """
    logger = MagicMock()
    monkeypatch.setattr(eval_sampling, "get_logger", lambda _name: logger)
    rig = _Rig(max_inflight=1)
    _emission(rig, "eval_online_samples_total").side_effect = RuntimeError("down")
    release = asyncio.Event()

    async def blocked(_case: EvalCase, _output: EvalOutput) -> GradeResult:
        """Hold the grade until ``release`` is set, then pass.

        Args:
            _case: The eval case (unused).
            _output: The graded output (unused).

        Returns:
            A passing grade.

        """
        _ = await release.wait()
        return _grade(passed=True)

    rig.grade_call.side_effect = blocked

    async with asyncio.timeout(_ANSWER_BOUND_S):
        _ = await rig.answer()
        assert await rig.answer() == _ANSWER
    release.set()
    await rig.proxy.drain()

    cast("MagicMock", logger.warning).assert_any_call(
        "online eval metric failed", metric="eval_online_samples_total", exc_info=True
    )


def test_grade_counter_labels_are_org_and_passed_only() -> None:
    """The grade counter is registered with exactly ``org`` and ``passed``.

    Why this test is important:
        Labels are a published contract and a cardinality bound; a content label would
        explode the series count and leak data.

    What it tests:
        ``eval_online_grades_total`` registers with labels ``["org", "passed"]``, and
        the sample and fact-error counters keep ``["outcome"]`` and ``[]``.
    """
    rig = _Rig()

    calls = cast("MagicMock", rig.metrics.counter).call_args_list
    assert (
        call(
            "eval_online_grades_total",
            "Graded online eval samples by organization and whether they passed.",
            ["org", "passed"],
        )
        in calls
    )
    assert (
        call("eval_online_samples_total", "Online eval samples by outcome.", ["outcome"])
        in calls
    )
    assert (
        call(
            "eval_online_fact_errors_total",
            "Online eval facts that failed to publish.",
            [],
        )
        in calls
    )
