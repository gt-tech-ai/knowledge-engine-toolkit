"""``admit_or_raise``: the once-per-query request-quota gate for a server.

A server calls it at the top of a query, before any model call, so the query's rewrite,
generation and title count as one request against the scope's per-minute quotas
(``TokenLedger.admit``). The outcome follows the same ``BudgetPolicy`` as a budget check:
an exhausted quota under ``soft`` / ``hard`` (or a ledger error under ``hard``) raises
``QuotaExceededError(reason="quota_exceeded")``; ``shadow`` serves and counts it. Every
refusal is counted (``ai_budget_would_exceed_total{org,outcome,reason}``, the series the
``TokenAccountingProxy`` shares) and recorded on the ledger as a ``refusal`` entry.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from techai_webutils.core.errors import QuotaExceededError
from techai_webutils.core.interfaces.token_ledger import (
    describe_binding,
    format_resets_at,
)
from techai_webutils.foundation.logger.logger import get_logger
from techai_webutils.foundation.tokens.policy import decide, refusing_enforcement

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.metrics import MetricsProvider
    from techai_webutils.core.interfaces.token_ledger import (
        Enforcement,
        TokenLedger,
        UsageScope,
    )
    from techai_webutils.foundation.tokens.policy import BudgetPolicy

logger = get_logger("quota_gate")
"""The gate's logger."""

QUERY_STEP = "query"
"""The ``step`` of a refusal recorded by the gate: the whole query, not one model call."""


async def admit_or_raise(
    ledger: TokenLedger,
    scope: UsageScope,
    policy: BudgetPolicy,
    metrics: MetricsProvider | None = None,
    step: str = QUERY_STEP,
) -> None:
    """Admit one query against the scope's request quotas, or raise.

    Args:
        ledger: Counts the request and records a refusal.
        scope: Who the query is charged to.
        policy: How an exhausted quota (or a ledger error) is enforced.
        metrics: Receives ``ai_budget_would_exceed_total``; ``None`` counts nothing.
        step: The step a refusal is recorded under.

    Raises:
        QuotaExceededError: The policy rejects the query; ``reason`` is the decision's
            (``quota_exceeded``, or ``ledger_error_fail_closed`` under ``hard``), with
            the refusing quota's ``binding`` and its ``resets_at`` when the ledger named
            them, so a caller can say whose quota it was and when it frees up.

    """
    decision = None
    error: Exception | None = None
    try:
        decision = await ledger.admit(scope)
    except Exception as exc:
        logger.warning("request admit failed", org_id=scope.org_id, exc_info=True)
        error = exc
    verdict = decide(policy, decision, error)
    if verdict.serve and not verdict.would_exceed:
        return
    outcome = "served" if verdict.serve else "refused"
    if metrics is not None:
        metrics.counter(
            "ai_budget_would_exceed_total",
            "Calls over budget by outcome: served (shadow) or refused.",
            ["org", "outcome", "reason"],
        ).inc(org=scope.org_id, outcome=outcome, reason=verdict.reason)
    if verdict.serve:
        return
    binding = decision.binding if decision else ""
    resets_at = decision.resets_at if decision else None
    await _record_refusal(
        ledger,
        scope,
        step,
        (verdict.reason, binding),
        refusing_enforcement(policy, decision),
    )
    msg = f"AI request quota exceeded for {describe_binding(binding, scope.org_id)}"
    raise QuotaExceededError(
        msg,
        org_id=scope.org_id,
        reason=verdict.reason,
        binding=binding,
        resets_at=format_resets_at(resets_at),
    )


async def _record_refusal(
    ledger: TokenLedger,
    scope: UsageScope,
    step: str,
    why: tuple[str, str],
    enforcement: Enforcement | None,
) -> None:
    """Record the refusal on the ledger; log a failure, never raise it.

    Args:
        ledger: Records the refusal.
        scope: Who the refused query was charged to.
        step: The step to record it under.
        why: The machine reason and the quota that refused (empty when unknown).
        enforcement: The level that refused, when the decision carried one.

    """
    reason, binding = why
    try:
        await ledger.record_refusal(scope, step, reason, binding, enforcement)
    except Exception:
        logger.warning(
            "request refusal record failed", org_id=scope.org_id, exc_info=True
        )
