"""``run_eval``: run a dataset through a system under test and grade it into a report.

Each ``EvalCase`` is answered by ``system``, graded by the ``Evaluator`` with every
``Grader``, and the per-case ``EvalResult``s are folded into one ``EvalReport``: the pass
rate, the mean score, each grader's mean score, and, against a baseline report from the
same dataset version, the cases that regressed. Cases run one at a time in dataset order,
so a run's cost and the system's load stay predictable; graders for one case run
concurrently inside the evaluator.

``report_eval_telemetry`` reports a finished run, from this one place (aiops does not
repeat it): every grade as an ``eval_score`` histogram observation labelled ``model``,
``prompt_version``, ``grader`` and ``mode`` (an ungraded grade is counted in
``eval_ungraded_total`` under the same labels instead), and, for each grader with a
baseline distribution, the injected ``DriftDetector``'s statistic as the
``eval_score_drift`` gauge labelled ``model``, ``prompt_version``, ``grader`` and ``org``
(the key's ``org_id``; ``""`` when the run has none), so two organizations' runs on the
same model, prompt version and grader set separate series. Labels never carry case text.
Telemetry is advisory: a metrics or detector failure is logged and the report is returned
unchanged (the gauge is then not set).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from statistics import fmean
from typing import TYPE_CHECKING

from techai_webutils.core.errors import InvalidInputError
from techai_webutils.core.interfaces.drift import ScoreDistribution
from techai_webutils.core.interfaces.evaluator import EvalReport
from techai_webutils.foundation.logger import get_logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from techai_webutils.core.interfaces.dataset import Dataset, EvalCase
    from techai_webutils.core.interfaces.drift import DriftDetector, DriftKey
    from techai_webutils.core.interfaces.evaluator import EvalResult, Evaluator
    from techai_webutils.core.interfaces.grader import EvalOutput, Grader
    from techai_webutils.core.interfaces.metrics import MetricsProvider

logger = get_logger(__name__)

SCORE_METRIC = "eval_score"
"""The histogram of grader scores, one observation per grade."""
UNGRADED_METRIC = "eval_ungraded_total"
"""The counter of grades that left a case ungraded; they are not in ``eval_score``."""
DRIFT_METRIC = "eval_score_drift"
"""The gauge holding each baselined grader's latest drift statistic."""
_SCORE_BUCKETS = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
"""The ``eval_score`` histogram's buckets over ``[0, 1]``."""


@dataclass(frozen=True, slots=True)
class EvalTelemetry:
    """Where a run reports its scores and drift, and the labels it reports them under."""

    metrics: MetricsProvider
    """Records the ``eval_score`` histogram and the ``eval_score_drift`` gauge."""
    key: DriftKey
    """The run's ``model``, ``prompt_version``, ``dataset`` and ``org_id``; its
    ``grader`` is replaced by each grade's own, and its ``org_id`` labels the drift
    gauge."""
    mode: str = "offline"
    """The ``mode`` label: ``offline`` for a dataset run, ``online`` for sampled
    traffic."""
    detector: DriftDetector | None = None
    """Checks each baselined grader's scores for drift; ``None`` sets no gauge."""
    baselines: Mapping[str, ScoreDistribution] = field(
        default_factory=dict[str, "ScoreDistribution"]
    )
    """The baseline distribution per grader name; a grader without one is not checked."""


async def run_eval(
    dataset: Dataset,
    system: Callable[[EvalCase], Awaitable[EvalOutput]],
    graders: Sequence[Grader],
    evaluator: Evaluator,
    *,
    baseline: EvalReport | None = None,
) -> EvalReport:
    """Answer and grade every case in ``dataset`` and summarize the run.

    Args:
        dataset: The cases, and the version the report is keyed on.
        system: The system under test: answers one case.
        graders: The graders every case is graded by.
        evaluator: Aggregates one case's grades into its result.
        baseline: An earlier report on the same dataset version; the cases that passed
            in it and fail now are the regressions.

    Returns:
        The report. The rates and means are over the graded cases only; a run with none
        graded (an empty dataset included) has ``None`` for both and ``graded`` 0.

    Raises:
        InvalidInputError: When ``baseline`` was measured on another dataset version;
            raised before any case is run.

    """
    version = dataset.version()
    if baseline is not None and baseline.dataset_version != version:
        msg = (
            f"baseline dataset version {baseline.dataset_version!r} does not match "
            f"{version!r}"
        )
        raise InvalidInputError(msg)
    results = [
        await evaluator.evaluate(case, await system(case), graders)
        async for case in dataset.cases()
    ]
    graded = [result for result in results if result.graded]
    return EvalReport(
        dataset_version=version,
        pass_rate=_mean([1.0 if result.passed else 0.0 for result in graded]),
        mean_score=_mean([result.score for result in graded]),
        per_grader=_per_grader(graded),
        regressions=_regressions(graded, baseline),
        results=tuple(results),
        graded=len(graded),
    )


def report_eval_telemetry(report: EvalReport, telemetry: EvalTelemetry) -> None:
    """Record every grade of ``report`` and each baselined grader's drift.

    Never raises: a metrics or detector failure is logged and the rest is skipped.

    Args:
        report: A finished run.
        telemetry: Where to report and under which labels.

    """
    try:
        scores = _observe_scores(report.results, telemetry)
        _set_drift(scores, telemetry)
    except Exception:
        logger.exception("eval telemetry failed")


def _labels(telemetry: EvalTelemetry) -> dict[str, str]:
    """Return the ``model`` and ``prompt_version`` labels every series carries.

    Args:
        telemetry: The run's telemetry.

    Returns:
        The two labels.

    """
    return {"model": telemetry.key.model, "prompt_version": telemetry.key.prompt_version}


def _observe_scores(
    results: Sequence[EvalResult], telemetry: EvalTelemetry
) -> dict[str, list[float]]:
    """Observe every grade in the ``eval_score`` histogram.

    Args:
        results: The run's results.
        telemetry: Where to report and under which labels.

    Returns:
        The scores by grader name, in result order.

    """
    histogram = telemetry.metrics.histogram(
        SCORE_METRIC,
        "Grader scores, one observation per grade",
        ["model", "prompt_version", "grader", "mode"],
        _SCORE_BUCKETS,
    )
    ungraded = telemetry.metrics.counter(
        UNGRADED_METRIC,
        "Grades that left a case ungraded (the case lacks the grader's reference)",
        ["model", "prompt_version", "grader", "mode"],
    )
    labels = _labels(telemetry)
    scores: defaultdict[str, list[float]] = defaultdict(list)
    for result in results:
        for grade in result.grades:
            if not grade.graded:
                ungraded.inc(1.0, grader=grade.grader, mode=telemetry.mode, **labels)
                continue
            histogram.observe(
                grade.score, grader=grade.grader, mode=telemetry.mode, **labels
            )
            scores[grade.grader].append(grade.score)
    return scores


def _set_drift(scores: Mapping[str, Sequence[float]], telemetry: EvalTelemetry) -> None:
    """Check each baselined grader for drift and set its ``eval_score_drift`` gauge.

    The gauge is labelled ``model``, ``prompt_version``, ``grader`` and ``org`` (the
    key's ``org_id``). ``org=""`` is a run with no org, a fleet-level series, never a
    tenant, so a per-org alert must not route on it. ``org`` is added here, not in
    ``_labels``, so the ``eval_score`` histogram keeps its labels. One series per org,
    model, prompt version and grader with a baseline; a series stays until the process
    restarts.

    Args:
        scores: The run's scores by grader name.
        telemetry: The detector, the baselines and the labels.

    """
    if telemetry.detector is None:
        return
    gauge = telemetry.metrics.gauge(
        DRIFT_METRIC,
        "Drift statistic of a grader's scores against its baseline",
        ["model", "prompt_version", "grader", "org"],
    )
    labels = _labels(telemetry)
    for grader, baseline in telemetry.baselines.items():
        current = ScoreDistribution.from_scores(
            scores.get(grader, ()),
            replace(telemetry.key, grader=grader),
            buckets=len(baseline.counts),
        )
        drift = telemetry.detector.detect(baseline, current)
        gauge.set(drift.statistic, grader=grader, org=telemetry.key.org_id, **labels)


def _mean(values: Sequence[float]) -> float | None:
    """Average ``values``, or ``None`` when there are none.

    Args:
        values: The values.

    Returns:
        Their mean, or ``None`` for no values.

    """
    return fmean(values) if values else None


def _per_grader(results: Sequence[EvalResult]) -> dict[str, float]:
    """Average each grader's score across every case it graded.

    Args:
        results: The run's graded results.

    Returns:
        The mean score by grader name.

    """
    scores: defaultdict[str, list[float]] = defaultdict(list)
    for result in results:
        for grade in result.grades:
            if grade.graded:
                scores[grade.grader].append(grade.score)
    return {name: fmean(values) for name, values in scores.items()}


def _regressions(
    results: Sequence[EvalResult], baseline: EvalReport | None
) -> tuple[str, ...]:
    """List the cases that passed in ``baseline`` and fail now.

    Args:
        results: The run's graded results.
        baseline: The earlier report, or ``None``.

    Returns:
        The regressed case ids, in dataset order; none without a baseline.

    """
    if baseline is None:
        return ()
    passed_before = {
        result.case_id for result in baseline.results if result.graded and result.passed
    }
    return tuple(
        result.case_id
        for result in results
        if not result.passed and result.case_id in passed_before
    )
