"""Config-selected ``DriftDetector`` factory (the ``clients/grader/builder.py`` pattern).

``DriftConfig.kind`` selects ``stub`` (the default: never drifts) or ``statistical``
(PSI over the bucketed scores against ``threshold``, silent below ``min_samples``). Each
backend is imported lazily. An unknown kind, a threshold at or below 0 or ``min_samples``
below 1 raises ``AppError(INVALID_INPUT)``.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, cast

from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Callable

    from techai_webutils.core.interfaces.drift import DriftDetector
    from techai_webutils.core.interfaces.fact_publisher import FactPublisher


class DriftKind(StrEnum):
    """The built-in drift detectors."""

    STUB = "stub"
    """Never reports drift (zero infrastructure, never false-fires)."""
    STATISTICAL = "statistical"
    """The population stability index over bucketed scores (pure Python)."""


@dataclass(frozen=True, slots=True)
class DriftConfig:
    """Drift detector configuration."""

    kind: str = DriftKind.STUB
    """A ``DriftKind`` value."""
    threshold: float = 0.2
    """The statistic above which a ``statistical`` check reports drift (PSI 0.2 is the
    usual "significant shift" line)."""
    min_samples: int = 50
    """The fewest scores a window needs before it is compared at all."""
    cube: str = "quality_drift"
    """The analytics cube a ``statistical`` detector's facts are filed under."""

    def __post_init__(self) -> None:
        """Reject a threshold at or below 0 or ``min_samples`` below 1.

        Raises:
            AppError: Drift threshold ``self.threshold`` must be above 0; drift
                min_samples ``self.min_samples`` must be at least 1.

        """
        if self.threshold <= 0:
            msg = f"drift threshold {self.threshold} must be above 0"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        if self.min_samples < 1:
            msg = f"drift min_samples {self.min_samples} must be at least 1"
            raise AppError(ErrorCode.INVALID_INPUT, msg)


def new_drift_detector_from_config(
    config: DriftConfig, *, facts: FactPublisher | None = None
) -> DriftDetector:
    """Build the drift detector ``config`` selects.

    Args:
        config: The kind and its thresholds.
        facts: Publishes a ``statistical`` detector's facts; ``None`` publishes none.
            The stub never publishes.

    Returns:
        The detector.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind.

    """
    match config.kind:
        case DriftKind.STUB:
            module = importlib.import_module("techai_webutils.clients.drift.stub")
            stub = cast("Callable[[], DriftDetector]", module.StubDriftDetector)
            return stub()
        case DriftKind.STATISTICAL:
            module = importlib.import_module("techai_webutils.clients.drift.statistical")
            statistical = cast(
                "Callable[..., DriftDetector]", module.StatisticalDriftDetector
            )
            return statistical(config, facts=facts)
        case _:
            msg = f"unknown drift kind: {config.kind!r}"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
