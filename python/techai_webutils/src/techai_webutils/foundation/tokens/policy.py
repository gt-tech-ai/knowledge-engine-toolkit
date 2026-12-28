"""Budget enforcement policy.

What the token-accounting decorator does with a ``BudgetDecision``.

``decide`` is the whole table:

| enforcement | within budget | exhausted            | ledger error                     |
|-------------|---------------|----------------------|----------------------------------|
| ``shadow``  | serve         | serve, would-exceed  | serve                            |
| ``soft``    | serve         | reject               | serve (fail open)                |
| ``hard``    | serve         | reject               | reject (fail closed)             |

A **stale** decision (``LIMITS_STALE_REASON``: the budget is marked as capped but its
limits expired) is a fourth column: ``hard`` rejects and ``soft`` or ``shadow`` serves,
counted but not "would exceed", whatever ``on_ledger_error`` says: the cap is known to
exist, so a ledger-error allowance does not apply.

A ledger error is a raised ``check_budget`` *or* a decision whose reason is
``LEDGER_UNAVAILABLE_REASON`` (a backend that failed open itself). ``on_ledger_error``
overrides the soft/hard default; ``shadow`` never rejects. With ``per_budget`` set, an
exhausted budget uses the enforcement its owner stored on it
(``BudgetDecision.enforcement``) when the decision carries one; ledger errors keep the
policy's own. Whatever level applies is then floored at the decision's enforcement
ceiling (``BudgetDecision.ceiling``), with or without ``per_budget``: a ``hard`` ceiling
on any node refuses an exhausted budget even under a ``shadow`` policy. A failed-open
decision that still carries a ceiling stricter than the policy's level takes that level's
ledger-error default, whatever ``on_ledger_error`` says (a ``hard`` ceiling fails closed
under a ``soft`` policy); a raised check, and a backend that reads its ceilings with its
limits (the Redis ledger), carry none, so the policy's own rule applies. A ceiling only
ever tightens. A rejection is a coded ``QuotaExceededError`` raised by the caller, before
the model call, and the refusal records the level that refused (``refusing_enforcement``).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from techai_webutils.core.interfaces.token_ledger import (
    LEDGER_UNAVAILABLE_REASON,
    LIMITS_STALE_REASON,
    Enforcement,
)

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.token_ledger import BudgetDecision

__all__ = [
    "BudgetPolicy",
    "Enforcement",
    "OnLedgerError",
    "Verdict",
    "decide",
    "effective_enforcement",
    "floor_enforcement",
    "refusing_enforcement",
]
"""``Enforcement`` is re-exported from core, so importers of this module keep working."""


class OnLedgerError(StrEnum):
    """What a ledger error does under ``soft`` or ``hard`` enforcement."""

    ALLOW = "allow"
    """Serve (fail open)."""
    DENY = "deny"
    """Reject (fail closed)."""


@dataclass(frozen=True, slots=True)
class BudgetPolicy:
    """The budget enforcement the token-accounting decorator applies."""

    enforcement: Enforcement = Enforcement.SHADOW
    """How an exhausted budget is enforced."""
    on_ledger_error: OnLedgerError | None = None
    """What a ledger error does; ``None`` takes the enforcement's default (``hard``
    denies, ``soft`` allows)."""
    per_budget: bool = False
    """Whether an exhausted budget is enforced at the level its owner stored on it
    (``BudgetDecision.enforcement``) instead of ``enforcement``; a decision without a
    level, and every ledger error, still follow ``enforcement``."""

    def ledger_error_action(self) -> OnLedgerError:
        """Return what a ledger error does under this policy.

        Returns:
            What a ledger error does under this policy.

        """
        if self.enforcement is Enforcement.SHADOW:
            return OnLedgerError.ALLOW
        if self.on_ledger_error is not None:
            return self.on_ledger_error
        return (
            OnLedgerError.DENY
            if self.enforcement is Enforcement.HARD
            else OnLedgerError.ALLOW
        )


@dataclass(frozen=True, slots=True)
class Verdict:
    """What to do with one call."""

    serve: bool
    """Whether the call may proceed."""
    would_exceed: bool
    """Whether the budget is exhausted (counted under ``shadow``; the rejection
    otherwise)."""
    reason: str
    """Why: the decision's reason (``limits_stale`` for a stale one),
    ``ledger_error_fail_open`` or ``ledger_error_fail_closed``."""


_STRICTNESS = {Enforcement.SHADOW: 0, Enforcement.SOFT: 1, Enforcement.HARD: 2}
"""How strictly each level enforces: a ceiling floors a level that ranks below it."""


def floor_enforcement(
    own: Enforcement | None, floor: Enforcement | None
) -> Enforcement | None:
    """Return ``own`` floored at ``floor``: the stricter of the two.

    A floor only ever raises an enforcement: ``None`` or ``shadow`` floors nothing, and
    ``None`` for ``own`` stays ``None``, so a budget that stores no level still falls to
    the policy's.

    Args:
        own: The level to floor.
        floor: The strictest ceiling, or ``None``.

    Returns:
        The floored level.

    """
    if own is None or floor is None:
        return own
    return own if _STRICTNESS[own] >= _STRICTNESS[floor] else floor


def effective_enforcement(policy: BudgetPolicy, decision: BudgetDecision) -> Enforcement:
    """Return the level that judges ``decision``.

    It is the budget's own level under ``per_budget`` when the decision carries one,
    else the policy's, then floored at the decision's ceiling.

    Args:
        policy: The budget policy.
        decision: The ledger's decision.

    Returns:
        The level that applies.

    """
    level = policy.enforcement
    if policy.per_budget and decision.enforcement is not None:
        level = decision.enforcement
    if (
        decision.ceiling is not None
        and _STRICTNESS[decision.ceiling] > _STRICTNESS[level]
    ):
        return decision.ceiling
    return level


def _ledger_error_action(
    policy: BudgetPolicy, decision: BudgetDecision | None
) -> OnLedgerError:
    """Return what a ledger error does, floored at the ceiling a decision carries.

    A raised check carries no ceiling and follows the policy, as does a failed-open
    decision from a backend that reads its ceilings with its limits (the Redis ledger's
    carry none). A failed-open decision that still carries a ceiling stricter than the
    policy's level takes that level's default (``hard`` denies), since an override set
    for a looser level does not loosen a ceiling.

    Args:
        policy: The budget policy.
        decision: The failed-open decision, or ``None`` when the check raised.

    Returns:
        Whether the ledger error serves or refuses.

    """
    ceiling = None if decision is None else decision.ceiling
    if ceiling is None or _STRICTNESS[ceiling] <= _STRICTNESS[policy.enforcement]:
        return policy.ledger_error_action()
    return BudgetPolicy(enforcement=ceiling).ledger_error_action()


def decide(
    policy: BudgetPolicy, decision: BudgetDecision | None, error: Exception | None
) -> Verdict:
    """Return the verdict for a budget check.

    The check answered ``decision`` or raised ``error``.

    Args:
        policy: What to do over budget or when the ledger fails.
        decision: The ledger's budget decision; ``None`` when it was not read.
        error: The ledger's failure, if any.

    Returns:
        The verdict for a budget check that answered ``decision``.

    """
    if (
        error is not None
        or decision is None
        or decision.reason == LEDGER_UNAVAILABLE_REASON
    ):
        if _ledger_error_action(policy, decision) is OnLedgerError.ALLOW:
            return Verdict(
                serve=True, would_exceed=False, reason="ledger_error_fail_open"
            )
        return Verdict(serve=False, would_exceed=False, reason="ledger_error_fail_closed")
    if decision.allowed:
        return Verdict(serve=True, would_exceed=False, reason=decision.reason)
    level = effective_enforcement(policy, decision)
    if decision.reason == LIMITS_STALE_REASON:
        return Verdict(
            serve=level is not Enforcement.HARD,
            would_exceed=False,
            reason=decision.reason,
        )
    return Verdict(
        serve=level is Enforcement.SHADOW, would_exceed=True, reason=decision.reason
    )


def refusing_enforcement(
    policy: BudgetPolicy, decision: BudgetDecision | None
) -> Enforcement | None:
    """Return the enforcement a refusal records: the level that refused.

    It is ``effective_enforcement``, the one ``decide`` judged the call by; a ledger
    error (no decision, or a failed-open one) refused by policy records none, and
    ``shadow`` never refuses.

    Args:
        policy: The budget policy that refused.
        decision: The budget decision that refused, or ``None`` when none was read.

    Returns:
        ``soft`` or ``hard``, else ``None``.

    """
    if decision is None or decision.reason == LEDGER_UNAVAILABLE_REASON:
        return None
    level = effective_enforcement(policy, decision)
    return None if level is Enforcement.SHADOW else level
