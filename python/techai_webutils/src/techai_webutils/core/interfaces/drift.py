"""``DriftDetector`` — whether a score distribution has drifted from a baseline.

The contract the drift tier implements: two bucketed distributions of grader scores in,
one ``DriftResult`` out. A ``ScoreDistribution`` counts ``GradeResult.score`` values (the
eval tier's own score type, ``[0, 1]``) into equal-width buckets and carries a
``DriftKey``, the labels the drift series carry: ``model``, ``prompt_version``,
``grader`` and ``org_id`` (the ``org`` label), plus the ``dataset`` an analytics fact is
filed under. No new eval type is defined here.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Iterable

SCORE_BUCKETS = 10
"""The default number of equal-width buckets over ``[0, 1]``."""
UNVERSIONED = "unversioned"
"""The ``prompt_version`` label until a versioned prompt is injected."""


@dataclass(frozen=True, slots=True)
class DriftKey:
    """What a score distribution measures: the labels its drift series carry."""

    model: str
    """The model the scored answers came from."""
    grader: str
    """The grader that produced the scores."""
    prompt_version: str = UNVERSIONED
    """The prompt version the answers were generated with."""
    dataset: str = ""
    """The dataset the scores were measured on (an analytics dimension)."""
    org_id: str = ""
    """The organization a drift fact is filed under and the ``org`` label of the
    ``eval_score_drift`` gauge; empty when the run has none."""


@dataclass(frozen=True, slots=True)
class ScoreDistribution:
    """Grader scores counted into equal-width buckets over ``[0, 1]``, with their key."""

    counts: tuple[int, ...]
    """Scores per bucket, lowest first; bucket ``i`` of ``n`` holds ``[i/n, (i+1)/n)``,
    and the last bucket also holds ``1.0``."""
    key: DriftKey
    """What the scores measure."""

    def __post_init__(self) -> None:
        """Reject a distribution with no buckets or a negative count (``INVALID_INPUT``).

        Raises:
            AppError: A score distribution has no buckets, or a negative count.

        """
        if not self.counts or any(count < 0 for count in self.counts):
            msg = "a score distribution needs at least one bucket and no negative count"
            raise AppError(ErrorCode.INVALID_INPUT, msg)

    @classmethod
    def from_scores(
        cls, scores: Iterable[float], key: DriftKey, *, buckets: int = SCORE_BUCKETS
    ) -> ScoreDistribution:
        """Count ``scores`` into ``buckets`` equal-width buckets.

        A score outside ``[0, 1]`` is clamped into it.

        Args:
            scores: The grader scores.
            key: What the scores measure.
            buckets: How many buckets; fewer than 1 is taken as 1.

        Returns:
            The bucketed distribution.

        """
        counts = [0] * max(buckets, 1)
        last = len(counts) - 1
        for score in scores:
            clamped = min(max(score, 0.0), 1.0)
            counts[min(int(clamped * len(counts)), last)] += 1
        return cls(counts=tuple(counts), key=key)

    @property
    def total(self) -> int:
        """The number of scores counted."""
        return sum(self.counts)

    @property
    def mean(self) -> float:
        """The mean score, each bucket taken at its midpoint (``0.0`` when empty)."""
        if not self.total:
            return 0.0
        width = 1.0 / len(self.counts)
        weighted = sum((i + 0.5) * width * c for i, c in enumerate(self.counts))
        return weighted / self.total


@dataclass(frozen=True, slots=True)
class DriftResult:
    """One drift check's verdict."""

    statistic: float
    """The drift statistic (PSI for ``statistical``; ``0.0`` when not measured)."""
    drifted: bool
    """Whether the statistic is over the detector's threshold."""
    method: str
    """How it was measured: ``psi``, ``stub`` or ``insufficient_samples``."""


class DriftDetector(ABC):
    """Decides whether a current score distribution has drifted from a baseline."""

    @abstractmethod
    def detect(
        self, baseline: ScoreDistribution, current: ScoreDistribution
    ) -> DriftResult:
        """Compare ``current`` with ``baseline``.

        Args:
            baseline: The reference distribution.
            current: The distribution being checked.

        Returns:
            The statistic, whether it is over the threshold, and the method.

        """
