"""Eval-gated promotion: the seam a promotion asks before it moves a candidate.

A promotion flow (a prompt version pin, a model registry) calls ``EvalGate.check`` with an
opaque candidate id and acts on the ``GateDecision``: it promotes only when ``passed``.
The gate knows how to run the offline suite for a candidate (an injected
``OfflineEvalRun``) and how to read the candidate's online sampled pass rate over a canary
window (an ``OnlinePassRateSource``); it never imports or knows the registry that calls
it.

The callers' contract is stable: every caller calls ``check(candidate)`` identically,
reads ``GateDecision.passed`` and records ``reason`` with both pass rates as the
promotion's audit evidence. A gate that cannot evaluate raises a coded ``AppError``
(``UNAVAILABLE`` or ``TIMEOUT``), and the caller refuses the promotion: the gate fails
closed, never silently open.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import timedelta

    from techai_webutils.core.interfaces.evaluator import EvalReport

type OfflineEvalRun = Callable[[str], Awaitable[EvalReport]]
"""Runs the offline suite for a candidate id and returns its report (the parity run)."""


@dataclass(frozen=True, slots=True)
class GateDecision:
    """Whether a candidate may be promoted, and the evidence for the verdict."""

    passed: bool
    """True only when every check the gate ran passed."""
    offline_pass_rate: float | None
    """The offline parity run's pass rate (None when the gate ran no offline suite)."""
    online_pass_rate: float | None
    """The online sampled pass rate over the canary window (None when the gate read none,
    or the window held no samples)."""
    threshold: float
    """The pass rate each check had to reach (the consumer's ``evals.pass_threshold``)."""
    reason: str
    """A human-readable verdict naming every check that failed, or why it passed."""


class OnlinePassRateSource(ABC):
    """Reads a candidate's online sampled pass rate over a recent window."""

    @abstractmethod
    async def pass_rate(self, candidate: str, window: timedelta) -> float | None:
        """Return the fraction of ``candidate``'s sampled live answers that passed.

        Args:
            candidate: The promotion subject (a prompt version id, a model id).
            window: How far back the canary window reaches.

        Returns:
            The pass rate in ``[0.0, 1.0]``, or None when the window holds no samples.

        Raises:
            AppError: The read failed (``UNAVAILABLE`` or ``TIMEOUT``).

        """


class EvalGate(ABC):
    """Decides whether a candidate passes its evals and may be promoted."""

    @abstractmethod
    async def check(self, candidate: str) -> GateDecision:
        """Evaluate ``candidate`` and return the verdict.

        Args:
            candidate: The promotion subject, opaque to the gate.

        Returns:
            The decision; the caller promotes only when ``passed``.

        Raises:
            AppError: The gate could not evaluate (``UNAVAILABLE`` or ``TIMEOUT``); the
                caller must refuse the promotion.

        """
