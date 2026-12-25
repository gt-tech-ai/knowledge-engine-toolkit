"""Token cost arithmetic: a versioned per-model price table.

``cost_of`` prices a call exactly, in ``Decimal``.

``cost_usd = (input * input_per_1k + output * output_per_1k + embed * embed_per_1k) /
1000``, quantized to the micro-dollar with banker's rounding. The price table is
configuration data; an unpriced model fails loudly rather than costing zero.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from techai_webutils.core.errors.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Mapping

    from techai_webutils.core.interfaces.token_ledger import UsageRecord

MICRO_DOLLAR = Decimal("0.000001")
"""The quantum every cost is rounded to."""

_PER = Decimal(1000)
"""Prices are per thousand tokens."""


class PriceBasis(StrEnum):
    """What kind of number a model's price is."""

    LIST = "list"
    """The provider's published list price."""
    CONTRACT = "contract"
    """A negotiated price the deployment actually pays."""
    SHADOW = "shadow"
    """A notional price for a model that costs nothing to call (self-hosted)."""


BILLED_BASES = (PriceBasis.LIST, PriceBasis.CONTRACT)
"""The bases that are money actually owed; ``SHADOW`` is notional."""


def metered_bases(
    spend: Mapping[PriceBasis, Decimal | int],
) -> tuple[PriceBasis, ...]:
    """Return the bases a budget meters for ``spend``: the headline basis.

    A budget meters billed spend (``LIST`` and ``CONTRACT``) whenever there is any, and
    shadow spend otherwise, so a scope served only by self-hosted models still has a
    budget that trips. It never adds shadow spend to billed spend: a shadow price is
    notional, and summing it with money owed overstates what the budget spent.

    Args:
        spend: Spend per basis over the window being metered; a missing basis is zero.

    Returns:
        ``BILLED_BASES`` when any billed basis has spend above zero, or when nothing was
        spent at all; ``(SHADOW,)`` when only shadow spend is above zero.

    """
    billed = any(spend.get(basis, 0) > 0 for basis in BILLED_BASES)
    if billed or spend.get(PriceBasis.SHADOW, 0) <= 0:
        return BILLED_BASES
    return (PriceBasis.SHADOW,)


def parse_basis(raw: str) -> PriceBasis:
    """Return the basis ``raw`` names, ``LIST`` when it is empty or unknown.

    A cost recorded without a known basis is counted as billed, so it is never metered
    as notional spend.

    Args:
        raw: A ``PriceBasis`` value, as a usage record stores it.

    Returns:
        The basis.

    """
    try:
        return PriceBasis(raw)
    except ValueError:
        return PriceBasis.LIST


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """A model's price in US dollars per thousand tokens."""

    input_per_1k: Decimal
    """Price per 1k prompt tokens."""
    output_per_1k: Decimal
    """Price per 1k completion tokens."""
    embed_per_1k: Decimal
    """Price per 1k embedding tokens."""
    basis: PriceBasis = PriceBasis.LIST
    """What kind of number this price is; ``LIST`` unless the builder says otherwise."""


@dataclass(frozen=True, slots=True)
class PriceTable:
    """A versioned set of model prices (configuration data)."""

    prices: Mapping[str, ModelPrice]
    """Price per model id."""
    version: str
    """Identifies this table; recorded on each usage as ``pricing_version``."""


def cost_of(record: UsageRecord, table: PriceTable) -> Decimal:
    """Return ``record``'s cost in US dollars, quantized to ``MICRO_DOLLAR`` (half-even).

    Args:
        record: The call's usage.
        table: Prices each model's tokens.

    Returns:
        ``record``'s cost in US dollars, quantized to ``MICRO_DOLLAR`` (half-even).

    Raises:
        AppError: ``INVALID_INPUT`` when ``record.model`` has no price in ``table``.

    """
    cost = estimate_cost(
        record.model,
        table,
        input_tokens=record.input_tokens,
        output_tokens=record.output_tokens,
        embed_tokens=record.embed_tokens,
    )
    if cost is None:
        raise AppError(
            ErrorCode.INVALID_INPUT,
            f"no price for model {record.model!r}",
            details={"model": record.model, "pricing_version": table.version},
        )
    return cost


def estimate_cost(
    model: str,
    table: PriceTable,
    *,
    input_tokens: int,
    output_tokens: int,
    embed_tokens: int = 0,
) -> Decimal | None:
    """Return the cost of the given tokens on ``model`` (micro-dollar, half-even).

    ``None`` when ``model`` has no price: a router estimating a candidate's cost treats an
    unpriced model as unknown rather than failing.

    Args:
        model: The model.
        table: Prices each model's tokens.
        input_tokens: The prompt's tokens.
        output_tokens: The answer's tokens.
        embed_tokens: The embedded tokens.

    Returns:
        The cost of the given tokens on ``model`` (micro-dollar, half-even).

    """
    price = table.prices.get(model)
    if price is None:
        return None
    total = (
        input_tokens * price.input_per_1k
        + output_tokens * price.output_per_1k
        + embed_tokens * price.embed_per_1k
    ) / _PER
    return total.quantize(MICRO_DOLLAR, rounding=ROUND_HALF_EVEN)


def price_basis_of(model: str, table: PriceTable) -> PriceBasis | None:
    """Return the basis of ``model``'s price, or ``None`` when it has no price.

    Args:
        model: The model.
        table: Prices each model's tokens.

    Returns:
        The price's basis, or ``None`` when ``model`` is unpriced.

    """
    price = table.prices.get(model)
    return None if price is None else price.basis
