"""``DraftCheck``: runs the configured ``RouteChecker`` on a draft, bounded and fail-open.

The gateway asks ``DraftCheck.verdict`` once per checked call. The checker runs under
``check_timeout_ms``; a timeout or a raised error sends the draft unchecked (``skipped``).
Each verdict is counted ``routed_check_total{verdict=ok|rejected|skipped}``. The draft is
never logged: a failure is logged with its error code only.
"""

from __future__ import annotations

import asyncio
from enum import StrEnum
from typing import TYPE_CHECKING, final

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.foundation.logger.logger import get_logger

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
    from techai_webutils.core.interfaces.routing import RouteChecker
    from techai_webutils.core.types.routing import Plan, RouteRequirements

CHECK_METRIC = "routed_check_total"
"""The counter of post-check verdicts."""

_MS_PER_S = 1000
"""Milliseconds per second (the timeout is configured in milliseconds)."""


class Verdict(StrEnum):
    """A post-check's outcome, as recorded on the decision and the metric."""

    OK = "ok"
    """The checker accepted the draft."""
    REJECTED = "rejected"
    """The checker rejected the draft."""
    SKIPPED = "skipped"
    """The checker timed out or failed, so the draft was sent unchecked."""


@final
class DraftCheck:
    """Runs one checker on drafts under a timeout, failing open."""

    def __init__(
        self,
        checker: RouteChecker,
        *,
        timeout_ms: int,
        metrics: MetricsProvider | None = None,
    ) -> None:
        """Bind the checker, its timeout and the verdict counter.

        Args:
            checker: Judges each draft.
            timeout_ms: How long a check may take before the draft is sent unchecked.
            metrics: Emits ``routed_check_total``; ``None`` emits nothing.

        """
        self._checker = checker
        self._timeout_s = timeout_ms / _MS_PER_S
        self._logger = get_logger("routed.check")
        self._counter: MetricCounter | None = None
        if metrics is not None:
            self._counter = metrics.counter(
                CHECK_METRIC, "Routed post-check verdicts.", ["verdict"]
            )

    async def verdict(
        self, plan: Plan, requirements: RouteRequirements, draft: str
    ) -> Verdict:
        """Return the checker's verdict on ``draft``; ``skipped`` on a timeout or error.

        Args:
            plan: The plan the draft was served under.
            requirements: What the call needed.
            draft: The served endpoint's answer (never logged).

        Returns:
            ``ok``, ``rejected`` or ``skipped``.

        """
        try:
            async with asyncio.timeout(self._timeout_s):
                result = await self._checker.check(plan, requirements, draft)
        except TimeoutError:
            self._logger.warning("route check timed out", error_code="TIMEOUT")
            return self._count(Verdict.SKIPPED)
        except (AppError, OSError) as exc:
            code = exc.code if isinstance(exc, AppError) else ErrorCode.UNAVAILABLE
            self._logger.warning("route check failed", error_code=str(code))
            return self._count(Verdict.SKIPPED)
        return self._count(Verdict.OK if result.ok else Verdict.REJECTED)

    def _count(self, verdict: Verdict) -> Verdict:
        """Count ``verdict`` and return it.

        Args:
            verdict: The outcome.

        Returns:
            ``verdict``.

        """
        if self._counter is not None:
            self._counter.inc(verdict=str(verdict))
        return verdict
