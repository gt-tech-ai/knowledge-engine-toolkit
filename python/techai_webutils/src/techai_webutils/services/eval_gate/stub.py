"""The ``stub`` eval gate: passes every candidate."""

from __future__ import annotations

from typing import TYPE_CHECKING, final, override

from techai_webutils.core.interfaces.eval_gate import EvalGate, GateDecision

if TYPE_CHECKING:
    from techai_webutils.services.eval_gate.config import EvalGateConfig

_REASON = "no baseline: the stub gate passes every candidate"
"""The stub's verdict reason, so the audit trail shows no eval ran."""


@final
class StubEvalGate(EvalGate):
    """Passes every candidate and runs nothing, until a baseline and window exist."""

    def __init__(self, config: EvalGateConfig) -> None:
        """Keep the threshold to report on each decision.

        Args:
            config: The gate configuration.

        """
        self._threshold = config.threshold

    @override
    async def check(self, candidate: str) -> GateDecision:
        """Pass ``candidate`` without evaluating it.

        Args:
            candidate: The promotion subject (unused).

        Returns:
            A passing decision with no pass rates and the stub's reason.

        """
        return GateDecision(
            passed=True,
            offline_pass_rate=None,
            online_pass_rate=None,
            threshold=self._threshold,
            reason=_REASON,
        )
