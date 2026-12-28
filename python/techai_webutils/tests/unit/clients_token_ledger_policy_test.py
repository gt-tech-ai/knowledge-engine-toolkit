"""Unit tests for the budget enforcement decision table."""

from __future__ import annotations

import dataclasses
from decimal import Decimal

import pytest

from techai_webutils.core.interfaces.token_ledger import (
    LEDGER_UNAVAILABLE_REASON,
    LIMITS_STALE_REASON,
    BudgetDecision,
)
from techai_webutils.core.interfaces.token_ledger import Enforcement as CoreEnforcement
from techai_webutils.foundation.tokens.policy import (
    BudgetPolicy,
    Enforcement,
    OnLedgerError,
    Verdict,
    decide,
    effective_enforcement,
    floor_enforcement,
    refusing_enforcement,
)

_ALLOWED = BudgetDecision(
    allowed=True, reason="within_budget", remaining_tokens=None, remaining_cost_usd=None
)
_EXHAUSTED = BudgetDecision(
    allowed=False,
    reason="budget_exhausted",
    remaining_tokens=0,
    remaining_cost_usd=Decimal(0),
)
_FAILED_OPEN = BudgetDecision(
    allowed=True,
    reason=LEDGER_UNAVAILABLE_REASON,
    remaining_tokens=None,
    remaining_cost_usd=None,
)
_ERROR = RuntimeError("redis down")


@pytest.mark.parametrize(
    ("enforcement", "decision", "error", "expected"),
    [
        (
            Enforcement.SHADOW,
            _ALLOWED,
            None,
            Verdict(serve=True, would_exceed=False, reason="within_budget"),
        ),
        (
            Enforcement.SHADOW,
            _EXHAUSTED,
            None,
            Verdict(serve=True, would_exceed=True, reason="budget_exhausted"),
        ),
        (
            Enforcement.SHADOW,
            None,
            _ERROR,
            Verdict(serve=True, would_exceed=False, reason="ledger_error_fail_open"),
        ),
        (
            Enforcement.SOFT,
            _ALLOWED,
            None,
            Verdict(serve=True, would_exceed=False, reason="within_budget"),
        ),
        (
            Enforcement.SOFT,
            _EXHAUSTED,
            None,
            Verdict(serve=False, would_exceed=True, reason="budget_exhausted"),
        ),
        (
            Enforcement.SOFT,
            None,
            _ERROR,
            Verdict(serve=True, would_exceed=False, reason="ledger_error_fail_open"),
        ),
        (
            Enforcement.HARD,
            _ALLOWED,
            None,
            Verdict(serve=True, would_exceed=False, reason="within_budget"),
        ),
        (
            Enforcement.HARD,
            _EXHAUSTED,
            None,
            Verdict(serve=False, would_exceed=True, reason="budget_exhausted"),
        ),
        (
            Enforcement.HARD,
            None,
            _ERROR,
            Verdict(serve=False, would_exceed=False, reason="ledger_error_fail_closed"),
        ),
    ],
)
def test_budget_decision_table(
    enforcement: Enforcement,
    decision: BudgetDecision | None,
    error: Exception | None,
    expected: Verdict,
) -> None:
    """Test every enforcement mode against three budget checks.

    They are allowed, exhausted and failed.

    **Why this test is important:**
      - The table is the whole rollout story (shadow → soft → hard); one wrong cell either
        blocks tenants during a dual run or lets a hard cap spend for free.

    **What it tests:**
      - shadow never rejects; soft and hard reject an exhausted budget
      - a ledger error serves under shadow and soft and denies under hard

    Args:
        enforcement: The policy's level.
        decision: The budget decision.
        error: The ledger's failure, if any.
        expected: The expected verdict.

    """
    assert decide(BudgetPolicy(enforcement=enforcement), decision, error) == expected


def test_soft_fails_open_on_ledger_error() -> None:
    """Test that soft enforcement serves when the ledger fails.

    That includes a ledger that failed open itself.

    **Why this test is important:**
      - A FinOps outage must not become a product outage under the default policy.

    **What it tests:**
      - a raised error and a ``ledger_unavailable_fail_open`` decision both serve under
        ``soft``
    """
    soft = BudgetPolicy(enforcement=Enforcement.SOFT)

    assert decide(soft, None, _ERROR).serve
    assert decide(soft, _FAILED_OPEN, None).serve


def test_hard_fails_closed_on_ledger_error() -> None:
    """Test that hard enforcement denies when the ledger can't answer.

    Unless the policy opts out.

    **Why this test is important:**
      - A missing accounting signal must not become unlimited spend under a hard cap, even
        when the backend reports the outage as a fail-open decision rather than raising.

    **What it tests:**
      - a ``ledger_unavailable_fail_open`` decision denies under ``hard``
      - ``on_ledger_error=ALLOW`` makes ``hard`` serve on a ledger error
    """
    hard = BudgetPolicy(enforcement=Enforcement.HARD)
    lenient = BudgetPolicy(
        enforcement=Enforcement.HARD, on_ledger_error=OnLedgerError.ALLOW
    )

    assert decide(hard, _FAILED_OPEN, None) == Verdict(
        serve=False, would_exceed=False, reason="ledger_error_fail_closed"
    )
    assert decide(lenient, None, _ERROR).serve


def test_enforcement_is_a_core_type_and_decisions_carry_none_by_default() -> None:
    """Test that ``Enforcement`` lives in core and a decision carries no level by default.

    **Why this test is important:**
      - A ledger backend reports a budget's own enforcement on its ``BudgetDecision``, so
        the enum must be importable from core; existing importers of the policy module and
        every backend that sets no level must keep working.

    **What it tests:**
      - ``core.interfaces.token_ledger.Enforcement`` is the policy module's
        ``Enforcement``
      - a ``BudgetDecision`` built without ``enforcement`` has ``None``
    """
    assert CoreEnforcement is Enforcement
    assert _EXHAUSTED.enforcement is None
    assert _with(_EXHAUSTED, Enforcement.HARD).enforcement is Enforcement.HARD


_LEVELS = (None, Enforcement.SHADOW, Enforcement.SOFT, Enforcement.HARD)
"""Every budget-level enforcement a decision can carry."""


@pytest.mark.parametrize("policy_level", list(Enforcement))
@pytest.mark.parametrize("budget_level", _LEVELS)
@pytest.mark.parametrize("per_budget", [False, True])
def test_per_budget_uses_the_budget_level_for_an_exhausted_budget(
    policy_level: Enforcement, budget_level: Enforcement | None, *, per_budget: bool
) -> None:
    """Test which enforcement decides an exhausted budget with and without ``per_budget``.

    **Why this test is important:**
      - An admin's ``hard`` budget must refuse calls even when the deployment default is
        ``shadow``, but only once a deployment opts in; without the flag nothing changes.

    **What it tests:**
      - exhausted: served exactly when the effective level is ``shadow``, where the
        effective level is the budget's when ``per_budget`` is set and the budget has one,
        else the policy's; ``would_exceed`` is always set
      - within budget: always served, whatever the levels

    Args:
        policy_level: The policy's level.
        budget_level: The budget's own level.
        per_budget: Whether each budget sets its level.

    """
    policy = BudgetPolicy(enforcement=policy_level, per_budget=per_budget)
    effective = budget_level if per_budget and budget_level is not None else policy_level

    exhausted = decide(policy, _with(_EXHAUSTED, budget_level), None)
    allowed = decide(policy, _with(_ALLOWED, budget_level), None)

    assert exhausted == Verdict(
        serve=effective is Enforcement.SHADOW,
        would_exceed=True,
        reason="budget_exhausted",
    )
    assert allowed.serve


def test_per_budget_leaves_ledger_errors_to_the_policy() -> None:
    """Test that a ledger error follows the policy's own enforcement under ``per_budget``.

    **Why this test is important:**
      - A failed-open decision carries no trustworthy budget level, so the deployment's
        fail-open/fail-closed choice must still decide it.

    **What it tests:**
      - a ``soft`` policy serves a failed-open decision that claims ``hard``
      - a ``hard`` policy rejects a raised check
    """
    soft = BudgetPolicy(enforcement=Enforcement.SOFT, per_budget=True)
    hard = BudgetPolicy(enforcement=Enforcement.HARD, per_budget=True)

    assert decide(soft, _with(_FAILED_OPEN, Enforcement.HARD), None).serve
    assert not decide(hard, None, _ERROR).serve


def _with(decision: BudgetDecision, level: Enforcement | None) -> BudgetDecision:
    """Return ``decision`` carrying the budget's own ``level``.

    Args:
        decision: The budget decision.
        level: The budget's level; ``None`` leaves it unset.

    Returns:
        ``decision`` carrying the budget's own ``level``.

    """
    return dataclasses.replace(decision, enforcement=level)


@pytest.mark.parametrize("on_ledger_error", [None, *OnLedgerError])
@pytest.mark.parametrize("policy_level", list(Enforcement))
@pytest.mark.parametrize("budget_level", [None, *Enforcement])
@pytest.mark.parametrize("per_budget", [True, False])
def test_a_stale_budget_refuses_only_at_hard_whatever_the_ledger_error_policy_says(
    policy_level: Enforcement,
    budget_level: Enforcement | None,
    on_ledger_error: OnLedgerError | None,
    *,
    per_budget: bool,
) -> None:
    """Test that a stale budget refuses at ``hard`` and nowhere else.

    **Why this test is important:**
      - A budget marked as capped whose limits expired is a cap that exists but cannot be
        read: ``on_ledger_error=allow`` is about an unreachable ledger, and must not turn
        a known hard cap into free spend.

    **What it tests:**
      - the verdict serves exactly when the effective level (the budget's under
        ``per_budget`` when it has one, else the policy's) is not ``hard``
      - the verdict never claims ``would_exceed`` and carries the reason ``limits_stale``
      - ``on_ledger_error`` changes nothing

    Args:
        policy_level: The policy's level.
        budget_level: The stale budget's marked level.
        on_ledger_error: The policy's ledger-error override.
        per_budget: Whether each budget sets its level.

    """
    policy = BudgetPolicy(
        enforcement=policy_level, on_ledger_error=on_ledger_error, per_budget=per_budget
    )
    effective = budget_level if per_budget and budget_level is not None else policy_level
    stale = dataclasses.replace(
        _EXHAUSTED, reason=LIMITS_STALE_REASON, enforcement=budget_level
    )

    assert decide(policy, stale, None) == Verdict(
        serve=effective is not Enforcement.HARD,
        would_exceed=False,
        reason=LIMITS_STALE_REASON,
    )


_STRICT_ORDER = (Enforcement.SHADOW, Enforcement.SOFT, Enforcement.HARD)
"""Every level, loosest first."""


@pytest.mark.parametrize("ceiling", [None, *Enforcement])
@pytest.mark.parametrize("policy_level", list(Enforcement))
@pytest.mark.parametrize("budget_level", _LEVELS)
@pytest.mark.parametrize("per_budget", [False, True])
def test_a_ceiling_floors_whichever_level_applies(
    ceiling: Enforcement | None,
    policy_level: Enforcement,
    budget_level: Enforcement | None,
    *,
    per_budget: bool,
) -> None:
    """Test that the enforcement ceiling floors the level ``decide`` applies.

    **Why this test is important:**
      - An owner sets a node's ceiling to ``hard`` so that no budget under it is ever
        served past its limit; a lower node must never weaken the enforcement set
        above it, and a floor on the budget's stored level alone would do nothing under
        ``per_budget=False``, or for a limit that stores no level.

    **What it tests:**
      - the effective level is the stricter of the ceiling and the level that would
        apply without it (the budget's under ``per_budget`` when it has one, else the
        policy's)
      - an exhausted budget is served exactly when that level is ``shadow``
      - ``refusing_enforcement`` names that level for a refusal, and nothing when served

    Args:
        ceiling: The strictest ceiling on the scope's nodes.
        policy_level: The policy's level.
        budget_level: The budget's own level.
        per_budget: Whether each budget sets its level.

    """
    policy = BudgetPolicy(enforcement=policy_level, per_budget=per_budget)
    unfloored = budget_level if per_budget and budget_level is not None else policy_level
    effective = (
        unfloored if ceiling is None else max(unfloored, ceiling, key=_STRICT_ORDER.index)
    )
    decision = dataclasses.replace(_EXHAUSTED, enforcement=budget_level, ceiling=ceiling)

    verdict = decide(policy, decision, None)

    assert effective_enforcement(policy, decision) is effective
    assert verdict.serve is (effective is Enforcement.SHADOW)
    expected = None if verdict.serve else effective
    assert refusing_enforcement(policy, decision) is expected


@pytest.mark.parametrize(
    ("ceiling", "policy", "budget_level", "expected"),
    [
        (Enforcement.HARD, BudgetPolicy(enforcement=Enforcement.SOFT), None, "hard"),
        (Enforcement.SHADOW, BudgetPolicy(enforcement=Enforcement.HARD), None, "hard"),
        (
            Enforcement.SOFT,
            BudgetPolicy(enforcement=Enforcement.HARD, per_budget=True),
            Enforcement.SHADOW,
            "soft",
        ),
    ],
)
def test_a_ceiling_only_tightens(
    ceiling: Enforcement,
    policy: BudgetPolicy,
    budget_level: Enforcement | None,
    expected: str,
) -> None:
    """Test the three named cases of the floor.

    **Why this test is important:**
      - These are the cases the floor exists for: a ``hard`` ceiling must refuse under
        a ``soft`` policy, a ``shadow`` ceiling must not loosen a ``hard`` policy, and a
        ``soft`` ceiling must lift a budget that stores ``shadow``.

    **What it tests:**
      - ``effective_enforcement`` of an exhausted decision is the expected level and
        the call is refused

    Args:
        ceiling: The strictest ceiling on the scope's nodes.
        policy: The budget policy.
        budget_level: The budget's own level.
        expected: The level that judges the call.

    """
    decision = dataclasses.replace(_EXHAUSTED, enforcement=budget_level, ceiling=ceiling)

    assert effective_enforcement(policy, decision) == expected
    assert decide(policy, decision, None).serve is False


def test_floor_enforcement_takes_the_stricter_level() -> None:
    """Test that ``floor_enforcement`` takes the stricter of a level and its floor.

    **Why this test is important:**
      - The ledger floors a budget's stored level with it; a level it left unset must
        stay unset, so the budget still falls to the policy's level.

    **What it tests:**
      - ``soft`` floored at ``hard`` is ``hard``, ``hard`` floored at ``shadow`` stays
        ``hard``, no floor keeps the level, and no level stays ``None``
    """
    assert floor_enforcement(Enforcement.SOFT, Enforcement.HARD) is Enforcement.HARD
    assert floor_enforcement(Enforcement.HARD, Enforcement.SHADOW) is Enforcement.HARD
    assert floor_enforcement(Enforcement.SOFT, None) is Enforcement.SOFT
    assert floor_enforcement(None, Enforcement.HARD) is None


@pytest.mark.parametrize(
    ("policy", "ceiling", "serve"),
    [
        (BudgetPolicy(enforcement=Enforcement.SOFT), Enforcement.HARD, False),
        (
            BudgetPolicy(
                enforcement=Enforcement.SOFT, on_ledger_error=OnLedgerError.ALLOW
            ),
            Enforcement.HARD,
            False,
        ),
        (BudgetPolicy(enforcement=Enforcement.SHADOW), Enforcement.SOFT, True),
        (BudgetPolicy(enforcement=Enforcement.HARD), Enforcement.SHADOW, False),
        (BudgetPolicy(enforcement=Enforcement.SOFT), None, True),
    ],
)
def test_a_ceiling_floors_a_ledger_error(
    policy: BudgetPolicy, ceiling: Enforcement | None, *, serve: bool
) -> None:
    """Test that a failed-open decision's ceiling floors what a ledger error does.

    **Why this test is important:**
      - "The strictest mode wins" holds on every path: a ``hard`` ceiling makes a
        ledger error refuse even under a ``soft`` policy (fail closed), and an override
        set for the looser level does not loosen it; a looser ceiling changes nothing.

    **What it tests:**
      - a ``soft`` policy under a ``hard`` ceiling refuses, with or without an
        ``allow`` override; a ``soft`` ceiling over ``shadow`` serves (``soft`` fails
        open); a ``shadow`` ceiling leaves ``hard`` closed; no ceiling follows the
        policy
      - a raised check carries no ceiling and follows the policy

    Args:
        policy: The budget policy.
        ceiling: The ceiling the failed-open decision carries.
        serve: Whether the call is served.

    """
    failed_open = dataclasses.replace(_FAILED_OPEN, ceiling=ceiling)

    assert decide(policy, failed_open, None).serve is serve
    assert decide(policy, None, _ERROR).serve is (
        policy.ledger_error_action() is OnLedgerError.ALLOW
    )


def test_a_ledger_error_refusal_records_no_enforcement() -> None:
    """Test that a refusal caused by a ledger error records no enforcement.

    **Why this test is important:**
      - A fail-closed refusal is the deployment's choice about an unreachable ledger,
        not a budget's level; naming one would blame a budget nobody exhausted.

    **What it tests:**
      - no decision, and a failed-open decision that claims ``hard``, record ``None``
    """
    hard = BudgetPolicy(enforcement=Enforcement.HARD, per_budget=True)

    assert refusing_enforcement(hard, None) is None
    failed_open = dataclasses.replace(_FAILED_OPEN, enforcement=Enforcement.HARD)
    assert refusing_enforcement(hard, failed_open) is None
