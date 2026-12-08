"""Unit tests for the drift tier: the factory, the stub and the statistical (PSI) kind.

The analytics publisher is the one external boundary, so ``FactPublisher`` is a spec'd
mock; everything else is the real tier.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock, create_autospec

import pytest

from techai_webutils.clients.drift import (
    DriftConfig,
    DriftKind,
    new_drift_detector_from_config,
)
from techai_webutils.clients.drift.statistical import StatisticalDriftDetector
from techai_webutils.clients.drift.stub import StubDriftDetector
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.drift import DriftKey, DriftResult, ScoreDistribution
from techai_webutils.core.interfaces.fact_publisher import FactPublisher

if TYPE_CHECKING:
    from techai_webutils.core.types.fact import Fact

_KEY = DriftKey(
    model="anthropic/sonnet",
    grader="llm_judge",
    prompt_version="p-3",
    dataset="golden",
    org_id="org-1",
)
_HAND_PSI = 0.3 * math.log(1.6) + 0.3 * math.log(2.5)
"""PSI of (0.8, 0.2) against (0.5, 0.5), worked by hand: sum of (q - p) * ln(q / p)."""


def _dist(*counts: int) -> ScoreDistribution:
    """Return a distribution of ``counts`` under the shared key.

    Args:
        *counts: Scores per bucket.

    Returns:
        The distribution.

    """
    return ScoreDistribution(counts=counts, key=_KEY)


def _publisher() -> MagicMock:
    """Return a spec'd mock of the analytics fact publisher.

    Returns:
        The mocked ``FactPublisher``.

    """
    return cast("MagicMock", create_autospec(FactPublisher, instance=True))


def test_new_drift_detector_from_config() -> None:
    """Test that the factory builds each kind and fails loudly on an unknown one.

    **Why this test is important:**
      - The kind is a config string; a typo must stop the boot instead of silently
        running no drift check (or the wrong one).

    **What it tests:**
      - the default config builds ``StubDriftDetector``; ``statistical`` builds
        ``StatisticalDriftDetector``
      - an unknown kind, a threshold of 0 and ``min_samples`` of 0 each raise
        ``AppError(INVALID_INPUT)``
    """
    assert isinstance(new_drift_detector_from_config(DriftConfig()), StubDriftDetector)
    statistical = new_drift_detector_from_config(DriftConfig(kind=DriftKind.STATISTICAL))
    assert isinstance(statistical, StatisticalDriftDetector)
    for bad in (
        lambda: new_drift_detector_from_config(DriftConfig(kind="ks-maybe")),
        lambda: DriftConfig(threshold=0.0),
        lambda: DriftConfig(min_samples=0),
    ):
        with pytest.raises(AppError) as caught:
            _ = bad()
        assert caught.value.code is ErrorCode.INVALID_INPUT


def test_stub_detector_reports_no_drift() -> None:
    """Test that the default detector never fires, whatever it is given.

    **Why this test is important:**
      - The stub is the default composition; a false drift alert from an unconfigured
        deploy would page someone for nothing (ship dark).

    **What it tests:**
      - wildly different and mismatched distributions both give exactly
        ``DriftResult(0.0, drifted=False, method="stub")``
      - the stub publishes no fact, even with a publisher injected
    """
    facts = _publisher()
    stub = new_drift_detector_from_config(
        DriftConfig(), facts=cast("FactPublisher", facts)
    )

    assert stub.detect(_dist(100, 0), _dist(0, 100)) == DriftResult(
        0.0, drifted=False, method="stub"
    )
    assert stub.detect(_dist(1), _dist(0, 0, 9)) == DriftResult(
        0.0, drifted=False, method="stub"
    )
    cast("MagicMock", facts.publish).assert_not_called()


def test_statistical_detector_psi_matches_hand_computed() -> None:
    """Test that the PSI statistic equals the hand-worked value and decides drift.

    **Why this test is important:**
      - The drift alert thresholds this number; a wrong formula fires on noise or never
        fires on a real shift.

    **What it tests:**
      - (80, 20) against (50, 50) gives PSI ``0.3·ln 1.6 + 0.3·ln 2.5`` (≈ 0.4159),
        drifted at threshold 0.2, method ``psi``
      - an identical distribution gives PSI 0.0, not drifted
      - an empty bucket on one side still gives a finite statistic
    """
    detector = new_drift_detector_from_config(DriftConfig(kind=DriftKind.STATISTICAL))

    shifted = detector.detect(_dist(50, 50), _dist(80, 20))
    same = detector.detect(_dist(50, 50), _dist(50, 50))
    emptied = detector.detect(_dist(50, 50), _dist(100, 0))

    assert shifted.statistic == pytest.approx(_HAND_PSI)
    assert (shifted.drifted, shifted.method) == (True, "psi")
    assert same.statistic == pytest.approx(0.0)
    assert (same.drifted, same.method) == (False, "psi")
    assert math.isfinite(emptied.statistic)
    assert emptied.drifted is True


def test_statistical_detector_insufficient_samples_no_drift() -> None:
    """Test that a window smaller than ``min_samples`` never reports drift.

    **Why this test is important:**
      - A handful of scores swings wildly; alerting on it is noise-firing.

    **What it tests:**
      - 10 current scores against ``min_samples=50`` give exactly statistic 0.0, not
        drifted, method ``insufficient_samples``, however shifted they are
    """
    detector = new_drift_detector_from_config(DriftConfig(kind=DriftKind.STATISTICAL))

    result = detector.detect(_dist(50, 50), _dist(10, 0))

    assert result == DriftResult(0.0, drifted=False, method="insufficient_samples")


def test_statistical_detector_refuses_mismatched_buckets() -> None:
    """Test that distributions bucketed differently are a coded input error.

    **Why this test is important:**
      - Comparing a 10-bucket baseline with a 2-bucket window bin by bin would give a
        meaningless statistic; the boundary must refuse it, not guess.

    **What it tests:**
      - a 2-bucket baseline against a 3-bucket window raises ``AppError(INVALID_INPUT)``
    """
    detector = new_drift_detector_from_config(DriftConfig(kind=DriftKind.STATISTICAL))

    with pytest.raises(AppError) as caught:
        _ = detector.detect(_dist(50, 50), _dist(30, 30, 40))

    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_statistical_detector_publishes_one_fact_per_detection() -> None:
    """Test that each detection is one ``quality_drift`` fact, fail-open.

    **Why this test is important:**
      - The console breaks drift down by grader and model from these facts; a publish
        failure must never fail the eval run that asked for the check.

    **What it tests:**
      - one detection publishes exactly one fact: cube ``quality_drift``, the key's org,
        dims ``detector/dataset/grader/model/prompt_version``, measures ``drift_score``
        (the PSI), ``eval_score`` (the window's bucket-midpoint mean, 0.8 * 0.25 +
        0.2 * 0.75) and ``drifted`` (1.0)
      - a publisher that raises still returns the same verdict
    """
    facts = _publisher()
    detector = new_drift_detector_from_config(
        DriftConfig(kind=DriftKind.STATISTICAL), facts=cast("FactPublisher", facts)
    )

    result = detector.detect(_dist(50, 50), _dist(80, 20))

    publish = cast("MagicMock", facts.publish)
    publish.assert_called_once()
    (fact,) = cast("list[Fact]", publish.call_args.args[0])
    assert (fact.cube, fact.org_id) == ("quality_drift", "org-1")
    assert dict(fact.dims) == {
        "detector": "psi",
        "dataset": "golden",
        "grader": "llm_judge",
        "model": "anthropic/sonnet",
        "prompt_version": "p-3",
    }
    assert dict(fact.measures) == pytest.approx({
        "drift_score": _HAND_PSI,
        "eval_score": 0.35,
        "drifted": 1.0,
    })
    publish.side_effect = RuntimeError("buffer closed")
    assert detector.detect(_dist(50, 50), _dist(80, 20)) == result


def test_score_distribution_buckets_scores() -> None:
    """Test that scores are counted into equal-width buckets, clamped to ``[0, 1]``.

    **Why this test is important:**
      - The runner builds every window with ``from_scores``; an off-by-one at 1.0 would
        index past the last bucket and lose the best scores.

    **What it tests:**
      - scores ``0.0, 0.49, 0.5, 1.0, 1.7, -0.2`` in two buckets count as ``(3, 3)``
      - a distribution with no buckets raises ``AppError(INVALID_INPUT)``
    """
    dist = ScoreDistribution.from_scores(
        [0.0, 0.49, 0.5, 1.0, 1.7, -0.2], _KEY, buckets=2
    )

    assert (dist.counts, dist.total) == ((3, 3), 6)
    with pytest.raises(AppError) as caught:
        _ = ScoreDistribution(counts=(), key=_KEY)
    assert caught.value.code is ErrorCode.INVALID_INPUT
