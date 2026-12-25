"""Property and unit tests for the token-ledger ``Decimal`` cost arithmetic."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.token_ledger import (
    Period,
    UsageRecord,
    UsageScope,
    UsageSummary,
)
from techai_webutils.foundation.tokens.cost import (
    BILLED_BASES,
    ModelPrice,
    PriceBasis,
    PriceTable,
    cost_of,
    metered_bases,
    parse_basis,
    price_basis_of,
)

_EXPECTED_EXPONENT = -6

_TABLE = PriceTable(
    prices={
        "nova-lite": ModelPrice(
            Decimal("0.00006"), Decimal("0.00024"), Decimal("0.00002")
        )
    },
    version="2026-10",
)
_MICRO = Decimal("0.000001")


def _record(
    model: str, input_tokens: int, output_tokens: int, embed_tokens: int
) -> UsageRecord:
    """Return a usage record for ``model`` with the given token counts.

    Args:
        model: The model.
        input_tokens: The prompt's tokens.
        output_tokens: The answer's tokens.
        embed_tokens: The embedded tokens.

    Returns:
        A usage record for ``model`` with the given token counts.

    """
    return UsageRecord(
        scope=UsageScope(org_id="org-1"),
        model=model,
        operation="generate",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        embed_tokens=embed_tokens,
        ts=datetime(2026, 10, 9, tzinfo=UTC),
    )


_tokens = st.integers(min_value=0, max_value=10_000_000)


@given(_tokens, _tokens, _tokens, st.integers(min_value=0, max_value=1_000_000))
def test_cost_is_non_negative_monotonic_and_exact(
    input_tokens: int, output_tokens: int, embed_tokens: int, extra: int
) -> None:
    """Test that cost is non-negative and monotonic in every token count.

    It is exact to the micro-dollar.

    **Why this test is important:**
      - Chargeback reconciles to the cent across millions of records; float drift or a
        rounding mode that is not banker's would make totals disagree between services.

    **What it tests:**
      - ``cost_of`` is a ``Decimal`` ≥ 0 quantized to 6 places
      - it equals ``(in*p_in + out*p_out + embed*p_embed) / 1000`` rounded half-even
      - adding ``extra`` tokens to any one count never lowers the cost

    Args:
        input_tokens: The prompt's tokens.
        output_tokens: The answer's tokens.
        embed_tokens: The embedded tokens.
        extra: Tokens added to one count.

    """
    cost = cost_of(
        _record("nova-lite", input_tokens, output_tokens, embed_tokens), _TABLE
    )
    price = _TABLE.prices["nova-lite"]
    exact = (
        input_tokens * price.input_per_1k
        + output_tokens * price.output_per_1k
        + embed_tokens * price.embed_per_1k
    ) / 1000

    assert isinstance(cost, Decimal)
    assert cost >= 0
    assert cost == exact.quantize(_MICRO, rounding="ROUND_HALF_EVEN")
    assert cost.as_tuple().exponent == _EXPECTED_EXPONENT
    assert (
        cost_of(
            _record("nova-lite", input_tokens + extra, output_tokens, embed_tokens),
            _TABLE,
        )
        >= cost
    )
    assert (
        cost_of(
            _record("nova-lite", input_tokens, output_tokens + extra, embed_tokens),
            _TABLE,
        )
        >= cost
    )
    assert (
        cost_of(
            _record("nova-lite", input_tokens, output_tokens, embed_tokens + extra),
            _TABLE,
        )
        >= cost
    )


def test_unknown_model_raises() -> None:
    """Test that a model with no price fails loudly instead of costing zero.

    **Why this test is important:**
      - A missing price that silently costs 0 makes a new model free in every budget and
        report.

    **What it tests:**
      - ``cost_of`` for an unpriced model raises ``AppError(INVALID_INPUT)`` naming the
        model
    """
    with pytest.raises(AppError) as caught:
        _ = cost_of(_record("gpt-unknown", 1, 1, 0), _TABLE)

    assert caught.value.code is ErrorCode.INVALID_INPUT
    assert caught.value.details == {"model": "gpt-unknown", "pricing_version": "2026-10"}


def test_price_basis_of_reports_the_basis_of_a_priced_model_and_none_otherwise() -> None:
    """A price's basis is readable by model id; an unpriced model has none.

    Why this test is important:
        The ledger records what kind of number each cost is; a shadow price must not
        be mistaken for a billed one, a negotiated price must not read as a list
        price, and a default price is a list price.

    What it tests:
        ``price_basis_of`` returns the declared basis (``SHADOW``, ``CONTRACT``),
        ``LIST`` when none is declared,
        and ``None`` for an unpriced model.
    """
    shadow = ModelPrice(Decimal(1), Decimal(1), Decimal(0), basis=PriceBasis.SHADOW)
    deal = ModelPrice(Decimal(1), Decimal(1), Decimal(0), basis=PriceBasis.CONTRACT)
    table = PriceTable(
        prices={"nova-lite": _TABLE.prices["nova-lite"], "local": shadow, "deal": deal},
        version="v",
    )

    assert price_basis_of("local", table) is PriceBasis.SHADOW
    assert price_basis_of("deal", table) is PriceBasis.CONTRACT
    assert price_basis_of("nova-lite", table) is PriceBasis.LIST
    assert price_basis_of("missing", table) is None


@pytest.mark.parametrize(
    ("spend", "expected"),
    [
        ({PriceBasis.LIST: 3, PriceBasis.SHADOW: 900}, BILLED_BASES),
        ({PriceBasis.SHADOW: Decimal("0.02")}, (PriceBasis.SHADOW,)),
        ({PriceBasis.CONTRACT: 4, PriceBasis.SHADOW: 50}, BILLED_BASES),
        ({}, BILLED_BASES),
        ({PriceBasis.LIST: 0, PriceBasis.SHADOW: 0}, BILLED_BASES),
    ],
    ids=["mixed", "all-shadow", "contract", "nothing", "zeros"],
)
def test_metered_bases_pick_the_headline_basis(
    spend: dict[PriceBasis, Decimal | int], expected: tuple[PriceBasis, ...]
) -> None:
    """Test that a budget meters billed spend when there is any, else shadow.

    **Why this test is important:**
      - Every budget reader (the hot-path check, a durable ledger, a report) must meter
        the same basis, or one screen shows a budget blown that another shows within.

    **What it tests:**
      - any list or contract spend → ``(LIST, CONTRACT)``; only shadow spend →
        ``(SHADOW,)``; no spend → the billed bases

    Args:
        spend: Spend per basis.
        expected: The metered bases.

    """
    assert metered_bases(spend) == expected


def test_parse_basis_counts_an_unknown_basis_as_list() -> None:
    """Test that a cost with no known basis is taken as billed.

    **Why this test is important:**
      - A cost recorded without a basis must never be metered as notional spend.

    **What it tests:**
      - ``shadow`` parses as ``SHADOW``; ``""`` and ``bogus`` parse as ``LIST``
    """
    assert parse_basis("shadow") is PriceBasis.SHADOW
    assert parse_basis("") is PriceBasis.LIST
    assert parse_basis("bogus") is PriceBasis.LIST


def test_summary_metered_cost_falls_back_to_the_total_without_a_split() -> None:
    """Test ``UsageSummary.metered_cost_usd`` with and without a per-basis split.

    **Why this test is important:**
      - A backend that does not split cost by basis must still report a metered cost.

    **What it tests:**
      - no ``metered_bases`` → ``cost_usd``; ``("shadow",)`` → the shadow cost alone
    """
    scope = UsageScope(org_id="org-1")
    unsplit = UsageSummary(scope=scope, period=Period.DAILY, cost_usd=Decimal("0.5"))
    split = UsageSummary(
        scope=scope,
        period=Period.DAILY,
        cost_usd=Decimal("0.5"),
        cost_by_basis={"shadow": Decimal("0.5")},
        metered_bases=("shadow",),
    )

    assert unsplit.metered_cost_usd == Decimal("0.5")
    assert split.metered_cost_usd == Decimal("0.5")
