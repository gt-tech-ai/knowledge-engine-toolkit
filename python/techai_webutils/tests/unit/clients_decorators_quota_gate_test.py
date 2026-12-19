"""Unit tests for ``admit_or_raise``, the once-per-query request-quota gate."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from techai_webutils.clients.decorators import admit_or_raise
from techai_webutils.core.errors import QuotaExceededError
from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
from techai_webutils.core.interfaces.token_ledger import (
    BudgetDecision,
    TokenLedger,
    UsageScope,
)
from techai_webutils.foundation.tokens.policy import BudgetPolicy, Enforcement

_SCOPE = UsageScope(org_id="org-1", workspace_id="w-1")
_OVER = BudgetDecision(
    allowed=False,
    reason="quota_exceeded",
    remaining_tokens=None,
    remaining_cost_usd=None,
    binding="workspace:w-1:rpm",
    enforcement=Enforcement.HARD,
    resets_at=datetime(2026, 12, 13, 9, 31, tzinfo=UTC),
)
_OK = BudgetDecision(
    allowed=True, reason="within_quota", remaining_tokens=None, remaining_cost_usd=None
)


def _ledger(decision: BudgetDecision | Exception) -> MagicMock:
    """Return a ledger whose ``admit`` answers ``decision`` (or raises it).

    Args:
        decision: The decision, or what the ledger raises.

    Returns:
        The ledger mock.

    """
    ledger = MagicMock(spec=TokenLedger)
    if isinstance(decision, Exception):
        ledger.admit = AsyncMock(side_effect=decision)
    else:
        ledger.admit = AsyncMock(return_value=decision)
    ledger.record_refusal = AsyncMock()
    return ledger


def _metrics() -> tuple[MagicMock, MagicMock]:
    """Return a metrics provider and the one counter it hands out.

    Returns:
        The provider and its counter.

    """
    counter = MagicMock(spec=MetricCounter)
    metrics = MagicMock(spec=MetricsProvider)
    cast("MagicMock", metrics.counter).return_value = counter
    return metrics, counter


@pytest.mark.asyncio
async def test_hard_over_quota_counts_records_and_raises() -> None:
    """Test that a refused query is counted, recorded as a refusal, then raised.

    **Why this test is important:**
      - A query refused by the request quota must show in the FinOps refusal panel and
        in aiops' enforcement events like any budget refusal, and must stop before any
        model call.

    **What it tests:**
      - ``QuotaExceededError`` naming the org, ``quota_exceeded``, the binding quota and
        when it resets (the caller names the refusing scope from them), its message
        naming the quota's scope and window
      - ``ai_budget_would_exceed_total`` rises by 1 with ``outcome="refused"``
      - ``record_refusal`` is awaited once with the step ``query``, the binding and the
        quota's ``hard`` enforcement
      - a ``record_refusal`` that raises does not replace the error
    """
    ledger = _ledger(_OVER)
    ledger.record_refusal = AsyncMock(side_effect=RuntimeError("down"))
    metrics, counter = _metrics()

    with pytest.raises(QuotaExceededError) as caught:
        await admit_or_raise(
            ledger, _SCOPE, BudgetPolicy(enforcement=Enforcement.HARD), metrics
        )

    assert caught.value.details == {
        "org_id": "org-1",
        "reason": "quota_exceeded",
        "binding": "workspace:w-1:rpm",
        "resets_at": "2026-12-13T09:31:00Z",
    }
    assert (
        caught.value.message == "AI request quota exceeded for workspace w-1 (per minute)"
    )
    cast("MagicMock", counter.inc).assert_called_once_with(
        org="org-1", outcome="refused", reason="quota_exceeded"
    )
    cast("AsyncMock", ledger.record_refusal).assert_awaited_once_with(
        _SCOPE, "query", "quota_exceeded", "workspace:w-1:rpm", Enforcement.HARD
    )


@pytest.mark.asyncio
async def test_shadow_over_quota_serves_and_counts_and_within_quota_is_silent() -> None:
    """Test that shadow counts an over-quota query without refusing it.

    **Why this test is important:**
      - Shadow is how a quota is dual-run before it is enforced; it must never block, and
        an in-quota query must cost no metric or ledger write.

    **What it tests:**
      - under ``SHADOW`` an over-quota query returns, counted ``outcome="served"``, and
        records no refusal
      - an in-quota query counts nothing and records nothing
      - a ledger error serves under ``SOFT`` and raises ``ledger_error_fail_closed``
        under ``HARD``
    """
    over, metrics, counter = _ledger(_OVER), *_metrics()
    await admit_or_raise(
        over, _SCOPE, BudgetPolicy(enforcement=Enforcement.SHADOW), metrics
    )
    cast("MagicMock", counter.inc).assert_called_once_with(
        org="org-1", outcome="served", reason="quota_exceeded"
    )
    cast("AsyncMock", over.record_refusal).assert_not_awaited()

    ok, quiet_metrics, quiet = _ledger(_OK), *_metrics()
    await admit_or_raise(
        ok, _SCOPE, BudgetPolicy(enforcement=Enforcement.HARD), quiet_metrics
    )
    cast("MagicMock", quiet.inc).assert_not_called()

    broken = _ledger(RuntimeError("redis down"))
    await admit_or_raise(broken, _SCOPE, BudgetPolicy(enforcement=Enforcement.SOFT))
    with pytest.raises(QuotaExceededError) as caught:
        await admit_or_raise(broken, _SCOPE, BudgetPolicy(enforcement=Enforcement.HARD))
    assert caught.value.details["reason"] == "ledger_error_fail_closed"
