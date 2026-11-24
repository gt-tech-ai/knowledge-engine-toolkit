"""The drift tier: whether a grader-score distribution drifts from its baseline.

``new_drift_detector_from_config`` builds the ``DriftDetector`` a ``DriftConfig`` names:
``stub`` (the default; never reports drift, so an unconfigured deploy never false-fires)
or ``statistical`` (the population stability index over bucketed scores, pure Python).
The statistical kind publishes one ``quality_drift`` analytics fact per detection through
an injected ``FactPublisher``.
"""

from techai_webutils.clients.drift.builder import (
    DriftConfig,
    DriftKind,
    new_drift_detector_from_config,
)
from techai_webutils.core.interfaces.drift import (
    DriftDetector,
    DriftKey,
    DriftResult,
    ScoreDistribution,
)

__all__ = [
    "DriftConfig",
    "DriftDetector",
    "DriftKey",
    "DriftKind",
    "DriftResult",
    "ScoreDistribution",
    "new_drift_detector_from_config",
]
