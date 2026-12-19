"""Budget decisions of the Redis token ledger: limits, what is left, and the verdict.

Pure functions over a ledger's reads: a ``Limit`` is one limits hash that caps tokens or
cost, a ``Standing`` what is left of it, and ``decide`` picks the most restrictive;
``strictest_ceiling`` folds the nodes' enforcement ceilings and ``capped`` applies it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from operator import itemgetter
from typing import TYPE_CHECKING, cast

from techai_webutils.clients.token_ledger.redis.scopes import (
    clamp_reset_day,
    next_reset,
    window_days,
)
from techai_webutils.core.interfaces.token_ledger import BudgetDecision, Enforcement
from techai_webutils.foundation.settings import CombineEntry, combine
from techai_webutils.foundation.tokens.cost import MICRO_DOLLAR

if TYPE_CHECKING:
    from datetime import date, datetime

    from techai_webutils.clients.token_ledger.redis.scopes import ScopeNode
    from techai_webutils.core.interfaces.token_ledger import Period

MICROS = Decimal(1_000_000)
"""Micro-dollars per dollar (the cost counter is an integer of micro-dollars)."""

ENFORCEMENT_RANK: dict[Enforcement | None, int] = {
    None: 0,
    Enforcement.SHADOW: 1,
    Enforcement.SOFT: 2,
    Enforcement.HARD: 3,
}
"""Strictness of a limit's enforcement: the exhausted limit that ranks highest is the one
a decision reports."""


@dataclass(frozen=True, slots=True)
class Limit:
    """One limits hash that caps tokens or cost: where it sits and what it allows."""

    node: ScopeNode
    """The scope node it limits."""
    period: Period
    """The period it covers."""
    tokens: int | None
    """The token cap, or ``None``."""
    cost_usd: Decimal | None
    """The cost cap, or ``None``."""
    enforcement: Enforcement | None
    """The limit's own enforcement, or ``None`` when it stores none."""
    reset_day: int
    """The day a monthly period starts on."""

    @property
    def binding(self) -> str:
        """The ``<level>:<id>:<period>`` string a decision names this limit by.

        Returns:
            The binding string.

        """
        return f"{self.node.key()}:{self.period.value}"


@dataclass(frozen=True, slots=True)
class Standing:
    """A limit and what is left of it."""

    limit: Limit
    """The limit."""
    remaining_tokens: int | None
    """Tokens left (``None`` without a token cap)."""
    remaining_cost: Decimal | None
    """Dollars left (``None`` without a cost cap)."""
    resets_at: datetime | None = None
    """When the limit's window next resets (``None`` for a rolling window)."""

    @property
    def exhausted(self) -> bool:
        """Whether a cap of this limit is used up.

        Returns:
            True when tokens or cost have nothing left.

        """
        return self.remaining_tokens == 0 or self.remaining_cost == 0


def strictest_enforcement(
    read: list[tuple[ScopeNode, Period, dict[str, str]]],
) -> Enforcement | None:
    """Return the strictest enforcement stored on any limits hash read.

    Args:
        read: The limits hashes found.

    Returns:
        The strictest stored enforcement, or ``None`` when none stores one.

    """
    levels = [parse_enforcement(fields.get("enforcement")) for _, _, fields in read]
    return max(levels, key=lambda e: ENFORCEMENT_RANK[e], default=None)


CEILING_RANKS = (Enforcement.SHADOW.value, Enforcement.SOFT.value, Enforcement.HARD.value)
"""The ceiling values, loosest first: the strictest ceiling is the lowest."""


def strictest_ceiling(read: list[tuple[ScopeNode, str | None]]) -> Enforcement | None:
    """Return the strictest enforcement ceiling stored on any node read.

    It folds the ``ceiling`` fields as the settings engine folds a ``strictest``
    constraint with the order ``lower`` over ``shadow < soft < hard``; a missing or
    unknown value is no ceiling.

    Args:
        read: Each node read with its stored ceiling, or ``None``.

    Returns:
        The strictest ceiling, or ``None`` when no node stores a known one.

    """
    entries = [
        CombineEntry(node=node.key(), value=raw)
        for node, raw in read
        if raw in CEILING_RANKS
    ]
    folded = combine("strictest", entries, order="lower", ranks=CEILING_RANKS)
    return None if folded.value is None else Enforcement(cast("str", folded.value))


def cap_enforcement(
    own: Enforcement | None, ceiling: Enforcement | None
) -> Enforcement | None:
    """Return ``own`` capped at ``ceiling``: the looser of the two.

    A ceiling only ever lowers an enforcement: ``None`` or ``hard`` caps nothing, and a
    decision with no enforcement of its own keeps none.

    Args:
        own: The decision's own enforcement.
        ceiling: The strictest ceiling on the scope's nodes.

    Returns:
        The capped enforcement.

    """
    if own is None or ceiling is None:
        return own
    return own if ENFORCEMENT_RANK[own] <= ENFORCEMENT_RANK[ceiling] else ceiling


def capped(decision: BudgetDecision, ceiling: Enforcement | None) -> BudgetDecision:
    """Return ``decision`` with its enforcement capped at ``ceiling``.

    Everything else (allowed, reason, binding, what is left) is unchanged.

    Args:
        decision: The decision the limits gave.
        ceiling: The strictest ceiling on the scope's nodes.

    Returns:
        The capped decision.

    """
    enforcement = cap_enforcement(decision.enforcement, ceiling)
    if enforcement == decision.enforcement:
        return decision
    return replace(decision, enforcement=enforcement)


def decide(standings: list[Standing]) -> BudgetDecision:
    """Return the decision of the most restrictive limit.

    Any exhausted limit refuses: the one with the strictest enforcement is reported (the
    first in node then period order on a tie). Otherwise the tightest remaining tokens
    (else cost) is reported, naming its limit.

    Args:
        standings: Every token or cost limit and what is left of it.

    Returns:
        The budget decision.

    """
    exhausted = [s for s in standings if s.exhausted]
    if exhausted:
        worst = max(exhausted, key=lambda s: ENFORCEMENT_RANK[s.limit.enforcement])
        return BudgetDecision(
            allowed=False,
            reason="budget_exhausted",
            remaining_tokens=worst.remaining_tokens,
            remaining_cost_usd=worst.remaining_cost,
            enforcement=worst.limit.enforcement,
            binding=worst.limit.binding,
            resets_at=worst.resets_at,
        )
    token_left = [
        (s.remaining_tokens, s) for s in standings if s.remaining_tokens is not None
    ]
    cost_left = [(s.remaining_cost, s) for s in standings if s.remaining_cost is not None]
    tightest = (
        min(token_left, key=itemgetter(0))[1]
        if token_left
        else min(cost_left, key=itemgetter(0))[1]
    )
    return BudgetDecision(
        allowed=True,
        reason="within_budget",
        remaining_tokens=min((left for left, _ in token_left), default=None),
        remaining_cost_usd=min((left for left, _ in cost_left), default=None),
        enforcement=tightest.limit.enforcement,
        binding=tightest.limit.binding,
    )


def parse_enforcement(raw: str | None) -> Enforcement | None:
    """Return the limit's stored enforcement, or ``None`` when it is missing or unknown.

    Args:
        raw: The stored enforcement value.

    Returns:
        The limit's stored enforcement.

    """
    if raw is None:
        return None
    try:
        return Enforcement(raw)
    except ValueError:
        return None


def parse_limits(
    read: list[tuple[ScopeNode, Period, dict[str, str]]],
) -> list[Limit]:
    """Return the limits among ``read`` that cap tokens or cost.

    Args:
        read: The limits hashes found.

    Returns:
        The token or cost limits, in node then period order.

    A callee raises ``ValueError``: A cap or reset day is not a number (the caller
    fails open).

    A callee raises ``decimal.InvalidOperation``: ``cost_usd`` is not a decimal (the
    caller fails open).

    """
    limits: list[Limit] = []
    for node, period, fields in read:
        tokens = fields.get("tokens")
        cost = fields.get("cost_usd")
        if tokens is None and cost is None:
            continue
        limits.append(
            Limit(
                node=node,
                period=period,
                tokens=int(tokens) if tokens is not None else None,
                cost_usd=Decimal(cost) if cost is not None else None,
                enforcement=parse_enforcement(fields.get("enforcement")),
                reset_day=clamp_reset_day(int(fields.get("reset_day") or 1)),
            )
        )
    return limits


def standing(
    limit: Limit,
    counters: dict[tuple[ScopeNode, date], tuple[int, int, int, int]],
    now: datetime,
) -> Standing:
    """Return what is left of ``limit`` given the counters read.

    Args:
        limit: The limit.
        counters: The day counters read, per (node, day).
        now: The current time.

    Returns:
        The limit, its remaining tokens and cost, and when its window next resets.

    """
    days = window_days(limit.period, limit.reset_day, now)
    spent = [0, 0, 0, 0]
    for day in days:
        for i, value in enumerate(counters[limit.node, day]):
            spent[i] += value
    remaining_tokens = None
    remaining_cost = None
    if limit.tokens is not None:
        remaining_tokens = max(limit.tokens - sum(spent[:3]), 0)
    if limit.cost_usd is not None:
        remaining_cost = max(
            limit.cost_usd - Decimal(spent[3]) / MICROS, Decimal(0)
        ).quantize(MICRO_DOLLAR)
    return Standing(
        limit,
        remaining_tokens,
        remaining_cost,
        resets_at=next_reset(limit.period, limit.reset_day, now),
    )
