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
import contextvars
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock, call, create_autospec

import pytest

from techai_webutils.clients.decorators import eval_sampling
from techai_webutils.clients.decorators.eval_sampling import (
    EvalSamplingOptions,
    EvalSamplingProxy,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.grader import (
    EvalOutput,
    EvalSource,
    Grader,
    GradeResult,
)
from techai_webutils.core.interfaces.online_eval import OnlineEvalCapture, OnlineEvalSink
from tests.eval_sampling_rig import ANSWER, Rig, capture_call, make_grade

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.dataset import EvalCase
    from techai_webutils.core.types.fact import Fact

_ANSWER_BOUND_S = 5.0
"""How long a test with a blocked grader lets an answer take before failing (an answer
never waits on a grade)."""

_TWO = 2
"""The number of samples a two-answer test records."""

_THREE = 3
"""The number of samples a three-answer test records."""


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
    rig = Rig()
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
        return make_grade(passed=True)

    rig.grade_call.side_effect = blocked

    async with asyncio.timeout(_ANSWER_BOUND_S):
        assert await rig.answer() == ANSWER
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
    rig = Rig(grade=AppError(ErrorCode.UNAVAILABLE, "judge down"))

    assert await rig.answer() == ANSWER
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
    rig = Rig(rate=0.0)

    assert rig.workflow.answer is rig.answer_call
    assert rig.workflow.name == "query"
    assert await rig.answer() == ANSWER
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
    rig = Rig()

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
    rig = Rig()
    gauge = cast("MagicMock", cast("MagicMock", rig.metrics.gauge).return_value)

    _ = await rig.answer()
    await rig.proxy.drain()
    rig.grade_call.return_value = make_grade(passed=False)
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
    rig = Rig()

    _ = await rig.answer()
    await rig.proxy.drain()

    [sample] = rig.recorded()
    assert (sample.org_id, sample.workspace_id, sample.request_id) == (
        "o-1",
        "w-1",
        "r-1",
    )
    assert (sample.model, sample.prompt_version, sample.trace_id) == ("m", "v1", "t-1")
    assert sample.grade == make_grade(passed=True)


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
    rig = Rig(max_inflight=1)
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
        return make_grade(passed=True)

    rig.grade_call.side_effect = blocked

    async with asyncio.timeout(_ANSWER_BOUND_S):
        _ = await rig.answer()
        assert await rig.answer() == ANSWER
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
    rig = Rig()
    publish = cast("MagicMock", rig.facts.publish)

    _ = await rig.answer()
    await rig.proxy.drain()

    [[fact]] = [cast("list[Fact]", c.args[0]) for c in publish.call_args_list]
    assert (fact.cube, fact.org_id) == ("eval_results", "o-1")
    assert fact.dims["source"] == "online"
    assert (fact.dims["model"], fact.dims["prompt_version"]) == ("m", "v1")
    assert dict(fact.measures) == {"passed": 1.0, "score": 1.0}

    quiet = Rig(rate=0.0)
    _ = await quiet.answer()
    cast("MagicMock", quiet.facts.publish).assert_not_called()

    publish.side_effect = RuntimeError("bus down")
    assert await rig.answer() == ANSWER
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
            capture=capture_call,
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
    rig = Rig()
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
    rig = Rig()
    gauge = cast("MagicMock", cast("MagicMock", rig.metrics.gauge).return_value)

    _ = await rig.answer("a?")
    _ = await rig.answer("other?")
    await rig.proxy.drain()
    rig.grade_call.return_value = make_grade(passed=False)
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
    rig = Rig(grade=grade)

    _ = await rig.answer(query)
    await rig.proxy.drain()

    assert rig.grades() == []
    assert rig.counted(outcome) == 1


def _emission(rig: Rig, metric: str) -> MagicMock:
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
    rig = Rig()
    _emission(rig, metric).side_effect = RuntimeError("registry down")

    assert await rig.answer() == ANSWER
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
    rig = Rig(max_inflight=1)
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
        return make_grade(passed=True)

    rig.grade_call.side_effect = blocked

    async with asyncio.timeout(_ANSWER_BOUND_S):
        _ = await rig.answer()
        assert await rig.answer() == ANSWER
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
    rig = Rig()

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


_REQUEST = contextvars.ContextVar("request", default="")
"""Stands in for a consumer's request scope (its usage scope or route context)."""


@pytest.mark.asyncio
async def test_the_grade_runs_in_the_callers_context() -> None:
    """The background grade sees the caller's context variables.

    Why this test is important:
        The judge's model calls are accounted to the request's org through a context
        variable; a grade that ran outside the caller's context would be charged to
        nobody.

    What it tests:
        A ``ContextVar`` set before the call is what the grader reads inside the grade,
        and resetting it after the call does not change what the grade saw.
    """
    rig = Rig()
    seen: list[str] = []
    release = asyncio.Event()

    async def grade(_case: EvalCase, _output: EvalOutput) -> GradeResult:
        """Wait for the reset, then read the request variable.

        Args:
            _case: The eval case (unused).
            _output: The graded output (unused).

        Returns:
            A passing grade.

        """
        _ = await release.wait()
        seen.append(_REQUEST.get())
        return make_grade(passed=True)

    rig.grade_call.side_effect = grade
    token = _REQUEST.set("org-1")
    _ = await rig.answer()
    _REQUEST.reset(token)
    release.set()
    await rig.proxy.drain()

    assert seen == ["org-1"]


@pytest.mark.asyncio
async def test_the_grader_receives_the_captured_sources() -> None:
    """The grader receives the capture's output, sources included.

    Why this test is important:
        A grounded judge grades against the sources the capture supplies; a proxy that
        rebuilt the output would drop them and leave every live answer ungraded.

    What it tests:
        A capture returning an output with one source hands the grader exactly that
        output.
    """
    output = EvalOutput(
        answer=ANSWER,
        citations=("d1",),
        trace_id="t-1",
        sources=(EvalSource(id="d1", text="t1"),),
    )
    rig = Rig()
    captured = capture_call(("pto?",), {}, ANSWER)
    assert captured is not None
    rig.proxy = EvalSamplingProxy(
        rig.inner,
        EvalSamplingOptions(
            grader=cast("Grader", rig.grader),
            sink=cast("OnlineEvalSink", rig.sink),
            capture=lambda _a, _k, _r: OnlineEvalCapture(
                case=captured.case,
                output=output,
                org_id="o-1",
                workspace_id="w-1",
                request_id="r-1",
                model="m",
                prompt_version="v1",
            ),
            sample_rate=1.0,
            rng=lambda: 0.5,
        ),
    )

    _ = await rig.answer()
    await rig.proxy.drain()

    rig.grade_call.assert_awaited_once_with(captured.case, output)
