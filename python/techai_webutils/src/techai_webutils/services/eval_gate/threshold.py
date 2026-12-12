"""The ``threshold`` eval gate: offline parity and the online canary, each at a threshold.

The offline suite is the parity gate: its pass rate must reach the threshold and it may
regress no case its baseline passed. The online sampled pass rate over the canary window
must reach the same threshold; a window with no samples fails, since nothing proves the
candidate live. Both checks always run, so the reason names every one that failed. A run
or read that fails raises a coded error and no decision is returned: the caller refuses
the promotion (fail-closed).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, final, override

from techai_webutils.core.errors import AppError, AppTimeoutError, UnavailableError
from techai_webutils.core.interfaces.eval_gate import EvalGate, GateDecision

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from techai_webutils.core.interfaces.eval_gate import (
        OfflineEvalRun,
        OnlinePassRateSource,
    )
    from techai_webutils.core.interfaces.evaluator import EvalReport
    from techai_webutils.services.eval_gate.config import EvalGateConfig


@final
class ThresholdEvalGate(EvalGate):
    """Requires the offline parity run and the online canary to reach the threshold."""

    def __init__(
        self,
        config: EvalGateConfig,
        *,
        offline: OfflineEvalRun,
        online: OnlinePassRateSource,
    ) -> None:
        """Hold the threshold, the window and the two evidence sources; no I/O.

        Args:
            config: The gate configuration.
            offline: Runs the offline suite for a candidate.
            online: Reads a candidate's online sampled pass rate.

        """
        self._config = config
        self._offline = offline
        self._online = online

    @override
    async def check(self, candidate: str) -> GateDecision:
        """Run both checks on ``candidate`` and decide.

        A failed run or read raises instead of deciding: ``TIMEOUT`` for a timeout,
        ``UNAVAILABLE`` otherwise, and a collaborator's own coded error keeps its code.

        Args:
            candidate: The promotion subject, opaque to the gate.

        Returns:
            The decision; ``passed`` only when both checks reach the threshold.

        """
        report = await _guarded("offline eval run", self._offline(candidate))
        online = await _guarded(
            "online pass rate read",
            self._online.pass_rate(candidate, self._config.canary_window),
        )
        threshold = self._config.threshold
        failures = [*_offline_failures(report, threshold)]
        if online is None:
            failures.append(
                "online canary: no sampled answers in the last "
                f"{self._config.canary_window_s:g}s"
            )
        elif online < threshold:
            failures.append(
                f"online canary: pass rate {online:.2f} below threshold {threshold:.2f}"
            )
        reason = (
            "; ".join(failures)
            if failures
            else f"offline {_rate(report.pass_rate)} and online {_rate(online)} "
            f"reach threshold {threshold:.2f}"
        )
        return GateDecision(
            passed=not failures,
            offline_pass_rate=report.pass_rate,
            online_pass_rate=online,
            threshold=threshold,
            reason=reason,
        )


def _rate(value: float | None) -> str:
    """Format a pass rate to two places; ``n/a`` when there is none.

    Args:
        value: The pass rate, or ``None``.

    Returns:
        The text.

    """
    return "n/a" if value is None else f"{value:.2f}"


def _offline_failures(report: EvalReport, threshold: float) -> list[str]:
    """Return why the offline parity run fails, if it does.

    Args:
        report: The offline run's report.
        threshold: The pass rate it must reach.

    Returns:
        One entry per failed parity condition; empty when it passes.

    """
    failures: list[str] = []
    if report.pass_rate is None:
        failures.append("offline parity: no graded cases")
    elif report.pass_rate < threshold:
        failures.append(
            f"offline parity: pass rate {report.pass_rate:.2f} below threshold "
            f"{threshold:.2f}"
        )
    if report.regressions:
        failures.append(
            f"offline parity: {len(report.regressions)} case(s) regressed against "
            "the baseline"
        )
    return failures


async def _guarded[T](what: str, call: Awaitable[T]) -> T:
    """Await ``call``, giving any uncoded failure a code.

    Args:
        what: The step, for the error message.
        call: The run or read to await.

    Returns:
        The call's result.

    Raises:
        AppError: The call's own coded error, unchanged.
        AppTimeoutError: The call timed out (``TIMEOUT``).
        UnavailableError: The call failed any other way (``UNAVAILABLE``).

    """
    try:
        return await call
    except AppError:
        raise
    except TimeoutError as exc:
        msg = f"eval gate: {what} timed out"
        raise AppTimeoutError(msg) from exc
    except Exception as exc:
        msg = f"eval gate: {what} failed"
        raise UnavailableError(msg) from exc
