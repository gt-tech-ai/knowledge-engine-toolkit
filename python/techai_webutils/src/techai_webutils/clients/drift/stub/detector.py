"""The ``stub`` drift detector: a deterministic no-drift verdict, no I/O."""

from __future__ import annotations

from typing import TYPE_CHECKING, final, override

from techai_webutils.core.interfaces.drift import DriftDetector, DriftResult

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.drift import ScoreDistribution

_NO_DRIFT = DriftResult(statistic=0.0, drifted=False, method="stub")
"""The stub's one verdict."""


@final
class StubDriftDetector(DriftDetector):
    """Reports no drift for any input, so the default composition never false-fires."""

    @override
    def detect(
        self, baseline: ScoreDistribution, current: ScoreDistribution
    ) -> DriftResult:
        """Return statistic 0, not drifted, method ``stub``.

        Args:
            baseline: Ignored.
            current: Ignored.

        Returns:
            The no-drift verdict.

        """
        return _NO_DRIFT


if TYPE_CHECKING:
    _INTERFACE_CHECK: type[DriftDetector] = StubDriftDetector
