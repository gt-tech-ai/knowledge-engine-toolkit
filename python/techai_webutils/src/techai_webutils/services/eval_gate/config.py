"""The eval gate's kinds and configuration, shared by the factory and its gates.

A leaf module: ``builder`` selects a gate from ``EvalGateConfig`` and each gate reads it,
so the config lives where neither imports the other.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from techai_webutils.core.errors import AppError, ErrorCode


class EvalGateKind(StrEnum):
    """The built-in eval gates."""

    STUB = "stub"
    """Passes every candidate (no baseline or canary window yet; wiring it is a no-op)."""
    THRESHOLD = "threshold"
    """Offline parity run and online canary pass rate, each at ``threshold``."""


@dataclass(frozen=True, slots=True)
class EvalGateConfig:
    """Eval gate configuration."""

    kind: str = EvalGateKind.STUB
    """An ``EvalGateKind`` value or a key of the injected ``backends``."""
    threshold: float = 0.8
    """The pass rate both checks must reach, in ``[0.0, 1.0]`` (the consumer maps its
    ``evals.pass_threshold`` here)."""
    canary_window_s: float = 3600.0
    """How far back, in seconds, the online pass rate is read (above zero)."""

    def __post_init__(self) -> None:
        """Refuse a threshold outside ``[0, 1]`` or a window that is not positive.

        Raises:
            AppError: ``INVALID_INPUT`` naming the bad field.

        """
        if math.isnan(self.threshold) or not 0.0 <= self.threshold <= 1.0:
            raise AppError(
                ErrorCode.INVALID_INPUT, "eval gate: threshold must be within [0, 1]"
            )
        if math.isnan(self.canary_window_s) or self.canary_window_s <= 0:
            raise AppError(
                ErrorCode.INVALID_INPUT, "eval gate: canary_window_s must be positive"
            )

    @property
    def canary_window(self) -> timedelta:
        """The canary window as a duration."""
        return timedelta(seconds=self.canary_window_s)
