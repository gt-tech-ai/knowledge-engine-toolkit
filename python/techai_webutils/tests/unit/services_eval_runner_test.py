"""Unit tests for ``run_eval``: a dataset run through a system, graded into a report."""

from __future__ import annotations

from typing import cast
from unittest.mock import AsyncMock, MagicMock, call, create_autospec

import pytest

from techai_webutils.core.errors.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.dataset import Dataset, EvalCase
from techai_webutils.core.interfaces.drift import (
    DriftDetector,
    DriftKey,
    DriftResult,
    ScoreDistribution,
)
from techai_webutils.core.interfaces.evaluator import EvalReport, EvalResult
from techai_webutils.core.interfaces.grader import EvalOutput, Grader, GradeResult
from techai_webutils.core.interfaces.metrics import (
    MetricCounter,
    MetricGauge,
    MetricHistogram,
    MetricsProvider,
)
from techai_webutils.services.eval_runner import (
    EvalTelemetry,
    report_eval_telemetry,
    run_eval,
)
from techai_webutils.services.evaluator import ThresholdEvaluator

_VERSION = "v-hash"
"""The mocked dataset's content hash."""
_THRESHOLD = 0.5
"""The score a grade and a case must reach to pass."""


def _dataset(*case_ids: str) -> Dataset:
    """Return a mocked dataset yielding one case per id, in order.

    Args:
        *case_ids: The case ids.

    Returns:
        The mocked dataset at version ``_VERSION``.

    """
    cases = [
        EvalCase(id=case_id, inputs={"query": case_id}, expected={}, metadata={})
        for case_id in case_ids
    ]
    stream = MagicMock()
    stream.configure_mock(**{"__aiter__.return_value": cases})
    dataset = MagicMock(spec=Dataset)
    dataset.cases = MagicMock(return_value=stream)
    dataset.version = MagicMock(return_value=_VERSION)
    return dataset


def _answer(case: EvalCase) -> EvalOutput:
    """Answer ``ok`` for case ``c1`` and ``wrong`` for every other case.

    Args:
        case: The case.

    Returns:
        The system's output.

    """
    text = "ok" if case.id == "c1" else "wrong"
    return EvalOutput(answer=text, citations=(), trace_id=f"t-{case.id}")


def _grader(name: str, good: float, bad: float) -> Grader:
    """Return a mocked grader scoring an ``ok`` answer ``good`` and any other ``bad``.

    Args:
        name: The grader's name.
        good: The score for ``ok``.
        bad: The score for anything else.

    Returns:
        The mocked grader; a grade passes at ``_THRESHOLD`` or above.

    """

    def grade(case: EvalCase, output: EvalOutput) -> GradeResult:
        """Score the output.

        Args:
            case: The case.
            output: The system's output.

        Returns:
            The verdict.

        """
        score = good if output.answer == "ok" else bad
        return GradeResult(
            grader=name, score=score, passed=score >= _THRESHOLD, rationale=case.id
        )

    grader = MagicMock(spec=Grader)
    grader.grade = AsyncMock(side_effect=grade)
    return grader


def _baseline(*passed: str, version: str = _VERSION) -> EvalReport:
    """Build a baseline report in which the ``passed`` cases passed.

    Args:
        *passed: The ids that passed in the baseline.
        version: The dataset version the baseline was measured on.

    Returns:
        The baseline.

    """
    return EvalReport(
        dataset_version=version,
        pass_rate=1.0,
        mean_score=1.0,
        per_grader={},
        regressions=(),
        results=tuple(
            EvalResult(case_id=case_id, grades=(), passed=True, score=1.0)
            for case_id in passed
        ),
    )


@pytest.mark.asyncio
async def test_run_eval_reports_every_case_and_the_means() -> None:
    """Test that a run grades every case and summarizes them in one report.

    **Why this test is important:**
      - The report gates promotion of a model or prompt; per-case results are what a
        reviewer reads to see which cases moved, and the means are what the gate reads.

    **What it tests:**
      - two cases, ``c1`` answered well and ``c2`` badly, graded by ``a`` (1.0 / 0.0)
        and ``b`` (0.8 / 0.4) → ``results`` in dataset order with ``c1`` passed and
        ``c2`` failed, ``pass_rate == 0.5``, ``mean_score == 0.55``, ``per_grader ==
        {a: 0.5, b: 0.6}``, the dataset's version, and no regressions without a baseline
      - the system is called once per case
    """
    system = AsyncMock(side_effect=_answer)

    report = await run_eval(
        _dataset("c1", "c2"),
        system,
        [_grader("a", 1.0, 0.0), _grader("b", 0.8, 0.4)],
        ThresholdEvaluator(pass_threshold=_THRESHOLD),
    )

    assert [(r.case_id, r.passed) for r in report.results] == [
        ("c1", True),
        ("c2", False),
    ]
    assert report.dataset_version == _VERSION
    assert report.pass_rate == pytest.approx(0.5)
    assert report.mean_score == pytest.approx(0.55)
    assert dict(report.per_grader) == pytest.approx({"a": 0.5, "b": 0.6})
    assert report.regressions == ()
    assert system.await_count == len(report.results)


@pytest.mark.asyncio
async def test_run_eval_lists_cases_that_regressed_from_the_baseline() -> None:
    """Test that a case passed in the baseline and failing now is a regression.

    **Why this test is important:**
      - A regression is the signal a change broke something that worked; a case that
        failed before and still fails is not one.

    **What it tests:**
      - a baseline in which ``c1`` and ``c2`` passed; now ``c2`` fails →
        ``regressions == ("c2",)``
    """
    report = await run_eval(
        _dataset("c1", "c2", "c3"),
        AsyncMock(side_effect=_answer),
        [_grader("a", 1.0, 0.0)],
        ThresholdEvaluator(pass_threshold=_THRESHOLD),
        baseline=_baseline("c1", "c2"),
    )

    assert report.regressions == ("c2",)


@pytest.mark.asyncio
async def test_run_eval_rejects_a_baseline_from_another_dataset_version() -> None:
    """Test that a baseline measured on other cases is refused.

    **Why this test is important:**
      - A dataset's version is its content hash; comparing against a baseline from a
        changed dataset would report regressions that are only changed cases.

    **What it tests:**
      - a baseline at version ``old`` → ``AppError`` with ``INVALID_INPUT``, before the
        system is called
    """
    system = AsyncMock(side_effect=_answer)

    with pytest.raises(AppError) as raised:
        _ = await run_eval(
            _dataset("c1"),
            system,
            [_grader("a", 1.0, 0.0)],
            ThresholdEvaluator(pass_threshold=_THRESHOLD),
            baseline=_baseline("c1", version="old"),
        )

    assert raised.value.code == ErrorCode.INVALID_INPUT
    system.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_empty_dataset_reports_no_rates() -> None:
    """Test that a run over no cases reports no rates rather than dividing by zero.

    **Why this test is important:**
      - An empty dataset is a misconfiguration the gate must see as a failure, not a
        crash and not a perfect score.

    **What it tests:**
      - no cases → ``results == ()``, ``pass_rate is None``, ``mean_score is None``,
        ``graded == 0``, ``per_grader == {}``
    """
    report = await run_eval(
        _dataset(),
        AsyncMock(side_effect=_answer),
        [_grader("a", 1.0, 0.0)],
        ThresholdEvaluator(pass_threshold=_THRESHOLD),
    )

    assert (report.results, report.pass_rate, report.mean_score) == ((), None, None)
    assert report.graded == 0
    assert dict(report.per_grader) == {}


_KEY_A = DriftKey(model="m-1", grader="a", prompt_version="p-2", dataset="golden")
"""The drift key grader ``a``'s baseline is filed under."""
_BASELINE_A = ScoreDistribution.from_scores([1.0] * 60, _KEY_A)
"""A baseline for grader ``a``: every score perfect."""


def _metrics(*, fail: bool = False) -> tuple[MagicMock, MagicMock, MagicMock]:
    """Return a mocked metrics provider and the histogram and gauge it hands out.

    Args:
        fail: Whether asking for a histogram raises.

    Returns:
        The provider, its ``eval_score`` histogram and its ``eval_score_drift`` gauge.

    """
    metrics = cast("MagicMock", create_autospec(MetricsProvider, instance=True))
    histogram = cast("MagicMock", create_autospec(MetricHistogram, instance=True))
    gauge = cast("MagicMock", create_autospec(MetricGauge, instance=True))
    if fail:
        cast("MagicMock", metrics.histogram).side_effect = RuntimeError("registry closed")
    else:
        cast("MagicMock", metrics.histogram).return_value = histogram
    cast("MagicMock", metrics.gauge).return_value = gauge
    return metrics, histogram, gauge


def _detector(result: DriftResult | AppError) -> MagicMock:
    """Return a mocked drift detector that returns ``result`` (or raises it).

    Args:
        result: The verdict, or the coded error ``detect`` raises.

    Returns:
        The mocked ``DriftDetector``.

    """
    detector = cast("MagicMock", create_autospec(DriftDetector, instance=True))
    detect = cast("MagicMock", detector.detect)
    if isinstance(result, AppError):
        detect.side_effect = result
    else:
        detect.return_value = result
    return detector


async def _run(telemetry: EvalTelemetry | None) -> EvalReport:
    """Run the two-case, two-grader eval and report it through ``telemetry``.

    Args:
        telemetry: Where scores and drift are reported; ``None`` reports nothing.

    Returns:
        The report.

    """
    report = await run_eval(
        _dataset("c1", "c2"),
        AsyncMock(side_effect=_answer),
        [_grader("a", 1.0, 0.0), _grader("b", 0.8, 0.4)],
        ThresholdEvaluator(pass_threshold=_THRESHOLD),
    )
    if telemetry is not None:
        report_eval_telemetry(report, telemetry)
    return report


@pytest.mark.asyncio
async def test_run_eval_emits_eval_score_and_drift_gauge() -> None:
    """Test that a run records every grade and each baselined grader's drift.

    **Why this test is important:**
      - The drift dashboards and alerts read only these two series; a missing label or
        an observation per case instead of per grade breaks every panel.

    **What it tests:**
      - one ``eval_score`` observation per grade (4), each labelled ``model``,
        ``prompt_version``, ``grader`` and ``mode`` (never case text)
      - grader ``a`` (the one with a baseline) is checked once against its baseline with
        its window ``(1.0, 0.0)`` and the gauge is set to the statistic under
        ``{model, prompt_version, grader, org}``, with ``org=""`` for a key with no
        org; grader ``b`` is not checked
    """
    metrics, histogram, gauge = _metrics()
    detector = _detector(DriftResult(statistic=0.3, drifted=True, method="psi"))
    telemetry = EvalTelemetry(
        metrics=cast("MetricsProvider", metrics),
        key=DriftKey(model="m-1", grader="", prompt_version="p-2", dataset="golden"),
        detector=cast("DriftDetector", detector),
        baselines={"a": _BASELINE_A},
    )

    _ = await _run(telemetry)

    labels = {"model": "m-1", "prompt_version": "p-2", "mode": "offline"}
    observe = cast("MagicMock", histogram.observe)
    assert sorted(observe.call_args_list, key=str) == sorted(
        [
            call(1.0, grader="a", **labels),
            call(0.8, grader="b", **labels),
            call(0.0, grader="a", **labels),
            call(0.4, grader="b", **labels),
        ],
        key=str,
    )
    cast("MagicMock", detector.detect).assert_called_once_with(
        _BASELINE_A, ScoreDistribution.from_scores([1.0, 0.0], _KEY_A)
    )
    cast("MagicMock", gauge.set).assert_called_once_with(
        0.3, model="m-1", prompt_version="p-2", grader="a", org=""
    )


@pytest.mark.asyncio
async def test_drift_gauge_carries_the_runs_org() -> None:
    """Test that the drift gauge is labelled with the run's organization.

    **Why this test is important:**
      - Without ``org``, two organizations' runs on the same model, prompt version and
        grader overwrite one series, and a per-org drift alert reads the wrong org.

    **What it tests:**
      - the gauge registers with exactly ``["model", "prompt_version", "grader", "org"]``
        and is set under ``org="org-a"`` from ``DriftKey.org_id``
      - no ``eval_score`` observation carries ``org`` (its labels are unchanged)
    """
    metrics, histogram, gauge = _metrics()
    detector = _detector(DriftResult(statistic=0.3, drifted=True, method="psi"))
    telemetry = EvalTelemetry(
        metrics=cast("MetricsProvider", metrics),
        key=DriftKey(
            model="m-1", grader="", prompt_version="p-2", dataset="golden", org_id="org-a"
        ),
        detector=cast("DriftDetector", detector),
        baselines={"a": _BASELINE_A},
    )

    _ = await _run(telemetry)

    cast("MagicMock", gauge.set).assert_called_once_with(
        0.3, model="m-1", prompt_version="p-2", grader="a", org="org-a"
    )
    cast("MagicMock", metrics.gauge).assert_called_once_with(
        "eval_score_drift",
        "Drift statistic of a grader's scores against its baseline",
        ["model", "prompt_version", "grader", "org"],
    )
    observed = cast("MagicMock", histogram.observe).call_args_list
    assert observed
    assert all("org" not in c.kwargs for c in observed)


@pytest.mark.asyncio
async def test_drift_emission_error_does_not_propagate() -> None:
    """Test that a failing metrics provider or detector never raises from the report.

    **Why this test is important:**
      - Drift is advisory: an eval run that already spent model calls on every case must
        return its report even when the telemetry around it breaks.

    **What it tests:**
      - a metrics provider that raises, and a detector that raises
        ``AppError(INVALID_INPUT)``, each still return the same report as a run with no
        telemetry
      - with the raising detector the drift gauge is never set
    """
    plain = await _run(None)
    broken_metrics, _, _ = _metrics(fail=True)
    metrics, _, gauge = _metrics()
    failing = _detector(AppError(ErrorCode.INVALID_INPUT, "bucket mismatch"))
    key = DriftKey(model="m-1", grader="")

    after_metrics = await _run(
        EvalTelemetry(metrics=cast("MetricsProvider", broken_metrics), key=key)
    )
    after_detector = await _run(
        EvalTelemetry(
            metrics=cast("MetricsProvider", metrics),
            key=key,
            detector=cast("DriftDetector", failing),
            baselines={"a": _BASELINE_A},
        )
    )

    assert after_metrics == plain
    assert after_detector == plain
    cast("MagicMock", gauge.set).assert_not_called()


def _abstaining(name: str, *ungraded: str) -> Grader:
    """Return a mocked grader that leaves the cases ``ungraded`` ungraded.

    Every other case scores 1.0 for ``ok`` and 0.0 for anything else.

    Args:
        name: The grader's name.
        *ungraded: The ids of the cases it cannot grade.

    Returns:
        The mocked grader.

    """

    def grade(case: EvalCase, output: EvalOutput) -> GradeResult:
        """Abstain on an ungraded case, else score the output.

        Args:
            case: The case.
            output: The system's output.

        Returns:
            The verdict.

        """
        if case.id in ungraded:
            return GradeResult.abstain(name, f"{case.id} has no reference")
        score = 1.0 if output.answer == "ok" else 0.0
        return GradeResult(name, score, passed=score >= _THRESHOLD, rationale=case.id)

    grader = MagicMock(spec=Grader)
    grader.grade = AsyncMock(side_effect=grade)
    return grader


@pytest.mark.asyncio
async def test_run_eval_rates_over_graded_cases_only() -> None:
    """Test that ungraded cases are in no rate, mean, per-grader mean or regression.

    **Why this test is important:**
      - A case no grader could grade must not read as a failure (a 0 in the mean) or a
        pass; the gate reads these rates to promote or block.

    **What it tests:**
      - one pass, one fail and one ungraded case → ``pass_rate 0.5``, ``mean_score 0.5``,
        ``graded 2``, per-grader mean over the two graded, three results kept
      - a case that passed in the baseline but is ungraded now is not a regression
      - every case ungraded → ``pass_rate None``, ``mean_score None``, ``graded 0``
    """
    evaluator = ThresholdEvaluator(pass_threshold=_THRESHOLD)
    report = await run_eval(
        _dataset("c1", "c2", "c3"),
        AsyncMock(side_effect=_answer),
        [_abstaining("a", "c3")],
        evaluator,
        baseline=_baseline("c1", "c3"),
    )
    nothing = await run_eval(
        _dataset("c1", "c3"),
        AsyncMock(side_effect=_answer),
        [_abstaining("a", "c1", "c3")],
        evaluator,
    )

    assert (report.pass_rate, report.mean_score, report.graded) == (0.5, 0.5, 2)
    assert dict(report.per_grader) == {"a": 0.5}
    assert [r.graded for r in report.results] == [True, True, False]
    assert report.regressions == ()
    assert (nothing.pass_rate, nothing.mean_score, nothing.graded) == (None, None, 0)


@pytest.mark.asyncio
async def test_telemetry_counts_ungraded_grades_and_never_observes_them() -> None:
    """Test that an ungraded grade is counted, not observed in ``eval_score``.

    **Why this test is important:**
      - A 0.0 observation for a case nobody could grade would drag the score
        distribution and trip the drift gauge.

    **What it tests:**
      - ``eval_ungraded_total`` is incremented once for the ungraded grade under the
        run's labels, and the histogram holds only the graded observation
    """
    metrics, histogram, _ = _metrics()
    counter = cast("MagicMock", create_autospec(MetricCounter, instance=True))
    cast("MagicMock", metrics.counter).return_value = counter
    telemetry = EvalTelemetry(
        metrics=cast("MetricsProvider", metrics),
        key=DriftKey(model="m-1", grader="", prompt_version="p-2", dataset="golden"),
    )
    report = await run_eval(
        _dataset("c1", "c3"),
        AsyncMock(side_effect=_answer),
        [_abstaining("a", "c3")],
        ThresholdEvaluator(pass_threshold=_THRESHOLD),
    )

    report_eval_telemetry(report, telemetry)

    labels = {"model": "m-1", "prompt_version": "p-2", "mode": "offline"}
    cast("MagicMock", counter.inc).assert_called_once_with(1.0, grader="a", **labels)
    cast("MagicMock", histogram.observe).assert_called_once_with(
        1.0, grader="a", **labels
    )
