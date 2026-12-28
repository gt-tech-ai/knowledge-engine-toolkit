"""Budget decisions of the Redis token ledger: limits, what is left, and the verdict.

Pure functions over a ledger's reads: ``Counters`` is one counter hash (tokens, and cost
per price basis), a ``Limit`` one limits hash that caps tokens or cost, a ``Standing``
what is left of it, and ``decide`` picks the most restrictive; ``strictest_ceiling``
folds the nodes' enforcement ceilings toward the strictest and ``floored`` applies it.
``Stale`` is a marked limit whose hash is gone, and ``FAILED_OPEN`` the answer to a Redis
failure.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from operator import itemgetter
from typing import TYPE_CHECKING, cast

from techai_webutils.clients.token_ledger.redis.scopes import (
    clamp_reset_day,
    next_reset,
    window_days,
)
from techai_webutils.core.interfaces.token_ledger import (
    LEDGER_UNAVAILABLE_REASON,
    LIMITS_STALE_REASON,
    BudgetDecision,
    Enforcement,
)
from techai_webutils.foundation.settings import CombineEntry, CombineSpec, combine
from techai_webutils.foundation.tokens.cost import (
    MICRO_DOLLAR,
    PriceBasis,
    metered_bases,
)
from techai_webutils.foundation.tokens.policy import floor_enforcement

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date, datetime

    from techai_webutils.clients.token_ledger.redis.scopes import ScopeNode
    from techai_webutils.core.interfaces.token_ledger import Period

MICROS = Decimal(1_000_000)
"""Micro-dollars per dollar (the cost counter is an integer of micro-dollars)."""

FAILED_OPEN = BudgetDecision(
    allowed=True,
    reason=LEDGER_UNAVAILABLE_REASON,
    remaining_tokens=None,
    remaining_cost_usd=None,
)
"""What the ledger answers when Redis fails: a ledger error, which the budget policy's
ledger-error rule judges. It carries no ceiling, since the ceilings are read with the
limits."""


@dataclass(frozen=True, slots=True)
class Stale:
    """A limit the marker names whose limits hash is gone."""

    binding: str
    """The marked limit, ``<level>:<id>:<period>``."""
    enforcement: Enforcement | None
    """The level the marker stores for it, or ``None`` when it is unreadable."""

    def decision(self, found: BudgetDecision | None = None) -> BudgetDecision:
        """Return the decision a stale limit gives: refused, its level on it.

        Args:
            found: The decision the readable limits gave, whose remaining allowance the
                stale decision keeps (a ranker reads it); ``None`` when none was read.

        Returns:
            A ``limits_stale`` decision naming this limit; the caller's policy decides
            whether it refuses.

        """
        return BudgetDecision(
            allowed=False,
            reason=LIMITS_STALE_REASON,
            remaining_tokens=None if found is None else found.remaining_tokens,
            remaining_cost_usd=None if found is None else found.remaining_cost_usd,
            enforcement=self.enforcement,
            binding=self.binding,
        )


TOTAL_COST_FIELD = "cost_micro_usd"
"""The counter field holding every basis's cost summed. Deprecated: it mixes notional
shadow spend with money owed, so no budget reads it; it is still written for readers of
the earlier layout, and read only to count spend recorded before the per-basis fields
existed."""


def cost_field(basis: PriceBasis) -> str:
    """Return the counter field holding ``basis``'s cost (``cost_micro_usd:<basis>``).

    Args:
        basis: The price basis.

    Returns:
        The field name.

    """
    return f"{TOTAL_COST_FIELD}:{basis.value}"


TOKEN_FIELDS = ("input_tokens", "output_tokens", "embed_tokens")
"""The token fields of a counter hash."""

COUNTER_FIELDS = (
    *TOKEN_FIELDS,
    TOTAL_COST_FIELD,
    *(cost_field(basis) for basis in PriceBasis),
)
"""Every field a counter read asks for, in the order ``Counters.from_reply`` reads."""


@dataclass(frozen=True, slots=True)
class Counters:
    """One counter hash, or a sum of them: tokens, and cost per price basis."""

    input_tokens: int = 0
    """Prompt tokens."""
    output_tokens: int = 0
    """Completion tokens."""
    embed_tokens: int = 0
    """Embedding tokens."""
    cost_micros: Mapping[PriceBasis, int] = field(default_factory=dict[PriceBasis, int])
    """Micro-dollars per price basis; a missing basis is zero."""

    unattributed_micros: int = 0
    """Micro-dollars recorded before the per-basis fields existed: what the deprecated
    total holds beyond them. Its basis is unknown, so it never decides the headline
    basis; it is metered under whichever basis heads the window."""

    @classmethod
    def from_reply(cls, reply: Sequence[int]) -> Counters:
        """Return the counters of one ``HMGET`` of ``COUNTER_FIELDS`` (missing is 0).

        Cost recorded before the per-basis fields existed is in the total alone: what the
        total holds beyond the per-basis fields is ``unattributed_micros``.

        Args:
            reply: The integer values, in ``COUNTER_FIELDS`` order.

        Returns:
            The counters.

        """
        tokens = len(TOKEN_FIELDS)
        total = reply[tokens]
        cost = dict(zip(PriceBasis, reply[tokens + 1 :], strict=True))
        return cls(
            input_tokens=reply[0],
            output_tokens=reply[1],
            embed_tokens=reply[2],
            cost_micros=cost,
            unattributed_micros=max(total - sum(cost.values()), 0),
        )

    def __add__(self, other: Counters) -> Counters:
        """Return the field-wise sum of two counters.

        Args:
            other: The counters to add.

        Returns:
            The sum.

        """
        cost = {
            basis: self.cost_micros.get(basis, 0) + other.cost_micros.get(basis, 0)
            for basis in PriceBasis
        }
        return Counters(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            embed_tokens=self.embed_tokens + other.embed_tokens,
            cost_micros=cost,
            unattributed_micros=self.unattributed_micros + other.unattributed_micros,
        )

    @property
    def tokens(self) -> int:
        """Every token counted: prompt, completion and embedding.

        Returns:
            The token total.

        """
        return self.input_tokens + self.output_tokens + self.embed_tokens

    @property
    def metered_bases(self) -> tuple[PriceBasis, ...]:
        """The bases a budget meters over these counters (the headline basis).

        Only spend whose basis is known decides it: unattributed spend never flips a
        window served by self-hosted models over to billed, where its shadow spend would
        no longer count.

        Returns:
            ``LIST`` and ``CONTRACT`` when any of that spend is above zero, else
            ``SHADOW`` when it is (``metered_bases``).

        """
        return metered_bases(self.cost_micros)

    @property
    def reported_micros(self) -> dict[PriceBasis, int]:
        """Micro-dollars per basis with the unattributed spend under the headline basis.

        Returns:
            Every basis's micro-dollars; the unattributed spend is added to the first of
            ``metered_bases``, so a budget never under-meters it.

        """
        reported = {basis: self.cost_micros.get(basis, 0) for basis in PriceBasis}
        reported[self.metered_bases[0]] += self.unattributed_micros
        return reported

    @property
    def metered_micros(self) -> int:
        """The micro-dollars a budget meters: the sum over ``metered_bases``.

        Returns:
            The metered cost in micro-dollars, unattributed spend included.

        """
        reported = self.reported_micros
        return sum(reported[basis] for basis in self.metered_bases)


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
"""The ceiling values, loosest first: the strictest ceiling is the highest."""


def strictest_ceiling(read: list[tuple[ScopeNode, str | None]]) -> Enforcement | None:
    """Return the strictest enforcement ceiling stored on any node read.

    It folds the ``ceiling`` fields as the settings engine folds a ``strictest``
    constraint with the order ``higher`` over ``shadow < soft < hard``, so ``hard`` on
    any node wins and a lower node can only tighten; a missing or unknown value is no
    ceiling.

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
    spec = CombineSpec(op="strictest", order="higher", ranks=CEILING_RANKS)
    folded = combine(spec, entries)
    return None if folded.value is None else Enforcement(cast("str", folded.value))


def floored(decision: BudgetDecision, ceiling: Enforcement | None) -> BudgetDecision:
    """Return ``decision`` carrying ``ceiling``, its stored enforcement floored at it.

    The budget policy floors the level it applies at ``ceiling`` too, so a ceiling binds
    with or without a stored level. Everything else (allowed, reason, binding, what is
    left) is unchanged; no ceiling leaves the decision as it was.

    Args:
        decision: The decision the limits gave.
        ceiling: The strictest ceiling on the scope's nodes.

    Returns:
        The floored decision.

    """
    if ceiling is None:
        return decision
    return replace(
        decision,
        enforcement=floor_enforcement(decision.enforcement, ceiling),
        ceiling=ceiling,
    )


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
    counters: dict[tuple[ScopeNode, date], Counters],
    now: datetime,
) -> Standing:
    """Return what is left of ``limit`` given the counters read.

    Tokens count every call. Cost meters the window's headline basis: billed spend
    (``list`` and ``contract``) when the window has any, else shadow spend; the two are
    never summed.

    Args:
        limit: The limit.
        counters: The day counters read, per (node, day).
        now: The current time.

    Returns:
        The limit, its remaining tokens and cost, and when its window next resets.

    """
    days = window_days(limit.period, limit.reset_day, now)
    spent = sum((counters[limit.node, day] for day in days), Counters())
    remaining_tokens = None
    remaining_cost = None
    if limit.tokens is not None:
        remaining_tokens = max(limit.tokens - spent.tokens, 0)
    if limit.cost_usd is not None:
        remaining_cost = max(
            limit.cost_usd - Decimal(spent.metered_micros) / MICROS, Decimal(0)
        ).quantize(MICRO_DOLLAR)
    return Standing(
        limit,
        remaining_tokens,
        remaining_cost,
        resets_at=next_reset(limit.period, limit.reset_day, now),
    )
