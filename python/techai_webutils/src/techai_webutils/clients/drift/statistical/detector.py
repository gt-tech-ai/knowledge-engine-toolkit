"""The ``statistical`` drift detector: the population stability index (PSI).

PSI compares two bucketed distributions as ``sum((q - p) * ln(q / p))`` over the buckets,
with ``p`` the baseline's and ``q`` the current window's share per bucket; an empty bucket
counts as a tiny share (``_EMPTY_SHARE``) so the statistic stays finite. ``drifted`` is
``statistic > threshold``. A window under ``min_samples`` is not compared
(``insufficient_samples``). Pure Python (``math``), no numpy or scipy.

Each detection publishes one fact to the configured cube (dims ``detector``, ``dataset``,
``grader``, ``model``, ``prompt_version``; measures ``drift_score``, ``eval_score``,
``drifted``) through the injected ``FactPublisher``. Publishing is fail-open: an error is
logged and never fails the detection.
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, final, override

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.drift import DriftDetector, DriftResult
from techai_webutils.core.types.fact import Fact
from techai_webutils.foundation.logger import get_logger

if TYPE_CHECKING:
    from collections.abc import Sequence

    from techai_webutils.clients.drift.builder import DriftConfig
    from techai_webutils.core.interfaces.drift import ScoreDistribution
    from techai_webutils.core.interfaces.fact_publisher import FactPublisher

logger = get_logger(__name__)

_EMPTY_SHARE = 1e-4
"""The share an empty bucket counts as, so ``ln(q / p)`` is always defined."""


def _shares(counts: Sequence[int]) -> list[float]:
    """Return each bucket's share of ``counts``, an empty bucket as ``_EMPTY_SHARE``.

    Args:
        counts: Scores per bucket.

    Returns:
        The shares, in bucket order.

    """
    total = sum(counts) or 1
    return [(c / total) or _EMPTY_SHARE for c in counts]


def psi(baseline: Sequence[int], current: Sequence[int]) -> float:
    """Return the population stability index of ``current`` against ``baseline``.

    Args:
        baseline: The reference counts per bucket.
        current: The checked counts per bucket, bucketed the same way.

    Returns:
        ``sum((q - p) * ln(q / p))`` over the buckets; 0 for identical shares.

    """
    return sum(
        (q - p) * math.log(q / p)
        for p, q in zip(_shares(baseline), _shares(current), strict=True)
    )


@final
class StatisticalDriftDetector(DriftDetector):
    """Reports drift when the PSI of the current window exceeds the threshold."""

    def __init__(
        self, config: DriftConfig, *, facts: FactPublisher | None = None
    ) -> None:
        """Bind the thresholds and the optional fact publisher.

        Args:
            config: ``threshold``, ``min_samples`` and the facts' ``cube``.
            facts: Publishes one fact per detection; ``None`` publishes none.

        """
        self._config = config
        self._facts = facts

    @override
    def detect(
        self, baseline: ScoreDistribution, current: ScoreDistribution
    ) -> DriftResult:
        """Compare ``current`` with ``baseline`` by PSI and publish the verdict as a fact.

        Args:
            baseline: The reference distribution.
            current: The distribution being checked.

        Returns:
            The PSI and whether it exceeds the threshold, or statistic 0 and
            ``insufficient_samples`` when either side has fewer than ``min_samples``
            scores.

        Raises:
            AppError: ``INVALID_INPUT`` when the two are bucketed differently.

        """
        if len(baseline.counts) != len(current.counts):
            msg = (
                f"drift distributions have {len(baseline.counts)} and "
                f"{len(current.counts)} buckets; they must match"
            )
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        if min(baseline.total, current.total) < self._config.min_samples:
            result = DriftResult(
                statistic=0.0, drifted=False, method="insufficient_samples"
            )
        else:
            statistic = psi(baseline.counts, current.counts)
            result = DriftResult(
                statistic=statistic,
                drifted=statistic > self._config.threshold,
                method="psi",
            )
        self._publish(current, result)
        return result

    def _publish(self, current: ScoreDistribution, result: DriftResult) -> None:
        """Publish ``result`` for ``current`` as one fact; never raise.

        Args:
            current: The checked distribution (its key and mean score).
            result: The verdict.

        """
        if self._facts is None:
            return
        key = current.key
        fact = Fact(
            cube=self._config.cube,
            org_id=key.org_id,
            ts=datetime.now(UTC),
            dims={
                "detector": result.method,
                "dataset": key.dataset,
                "grader": key.grader,
                "model": key.model,
                "prompt_version": key.prompt_version,
            },
            measures={
                "drift_score": result.statistic,
                "eval_score": current.mean,
                "drifted": 1.0 if result.drifted else 0.0,
            },
            idempotency_key=str(uuid.uuid4()),
        )
        try:
            self._facts.publish([fact])
        except Exception:
            logger.exception("drift fact publish failed")


if TYPE_CHECKING:
    _INTERFACE_CHECK: type[DriftDetector] = StatisticalDriftDetector
