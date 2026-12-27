"""Unit tests for the ``cost_aware`` candidate ranker."""

from __future__ import annotations

from decimal import Decimal
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from techai_webutils.clients.model_gateway.routed.catalog import (
    ModelCatalog,
    parse_routes,
)
from techai_webutils.clients.model_gateway.routed.ranker import (
    candidate_ranker_from_config,
)
from techai_webutils.core.errors import AppError, ErrorCode, RoutingRefusedError
from techai_webutils.core.interfaces.model_gateway import RouteContext
from techai_webutils.core.interfaces.token_ledger import (
    BudgetDecision,
    Period,
    TokenLedger,
    UsageScope,
    UsageSummary,
)
from techai_webutils.core.types.routing import (
    PlanInput,
    Route,
    RouteRequirements,
    RoutingPolicy,
)
from techai_webutils.foundation.tokens.cost import ModelPrice, PriceTable

_PRICES = PriceTable(
    prices={
        "anthropic/sonnet": ModelPrice(Decimal("0.003"), Decimal("0.015"), Decimal(0)),
        "anthropic/haiku": ModelPrice(Decimal("0.001"), Decimal("0.005"), Decimal(0)),
        "meta/small": ModelPrice(Decimal("0.0001"), Decimal("0.0002"), Decimal(0)),
    },
    version="test",
)
_REQ = RouteRequirements(prompt_tokens=1000, max_tokens=1000)
_GEN = Route("generate", "anthropic/sonnet")
_FAST = Route("rewrite", "anthropic/haiku")
"""A route on the fast tier: Haiku only."""
_ANSWER = Route("answer", "anthropic/sonnet", preferred=("anthropic/haiku",))
"""A route whose tier is Sonnet, then Haiku."""
_WHOLE = Route(
    "generate", "anthropic/sonnet", preferred=("anthropic/haiku", "meta/small")
)
"""A route whose tier holds the whole catalog, so only the objective orders it."""


def _catalog(catalog_raw: dict[str, object]) -> ModelCatalog:
    """Return the fixture catalog.

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    Returns:
        The fixture catalog.

    """
    return ModelCatalog.from_mapping(catalog_raw, priced_ids=None)


def _ledger(spent: str, remaining: str) -> MagicMock:
    """Return a ledger mock reporting ``spent`` dollars used and ``remaining`` left.

    Args:
        spent: The budget spent.
        remaining: The budget left.

    Returns:
        A ledger mock reporting ``spent`` dollars used and ``remaining`` left.

    """
    ledger = MagicMock(spec=TokenLedger)
    scope = UsageScope(org_id="org-1")
    ledger.usage = AsyncMock(
        return_value=UsageSummary(
            scope=scope, period=Period.MONTHLY, cost_usd=Decimal(spent)
        )
    )
    ledger.check_budget = AsyncMock(
        return_value=BudgetDecision(
            allowed=True,
            reason="within_budget",
            remaining_tokens=None,
            remaining_cost_usd=Decimal(remaining),
        )
    )
    return ledger


async def _rank(
    catalog: ModelCatalog,
    *,
    slo: str = "",
    policy: RoutingPolicy | None = None,
    route: Route = _GEN,
    ledger: MagicMock | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Rank the catalog and return the ordered keys and the rejections.

    Args:
        catalog: The catalog.
        slo: The objective.
        policy: The routing policy.
        route: The route.
        ledger: The token ledger.

    Returns:
        The ordered keys and the rejections.

    """
    ranker = candidate_ranker_from_config(
        {"kind": "cost_aware"}, prices=_PRICES, ledger=ledger
    )
    result = await ranker.rank(
        RouteContext(tenant_id="org-1", slo=slo),
        route,
        catalog.refs,
        PlanInput(
            query="q",
            candidates=catalog.refs,
            requirements=_REQ,
            policy=policy or RoutingPolicy(),
        ),
    )
    return [ref.key for ref in result.ordered], dict(result.rejections)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("slo", "first", "last"),
    [
        ("cost", "meta/small@local", "anthropic/sonnet@usw2"),
        ("latency", "meta/small@local", "anthropic/sonnet@usw2"),
        ("quality", "anthropic/sonnet@use1", "meta/small@local"),
        ("balanced", "anthropic/haiku@use1", None),
    ],
)
async def test_cost_aware_orders_by_objective(
    catalog_raw: dict[str, object], slo: str, first: str, last: str | None
) -> None:
    """Test that each objective orders endpoints by its own measure.

    **Why this test is important:**
      - The objective is how a tenant trades cost for quality; each must actually reorder.
        The route's tier holds the whole catalog, so only the objective decides.

    **What it tests:**
      - ``cost`` and ``latency`` put the small model first; ``quality`` puts Sonnet first;
        ``balanced`` (0.5 quality, 0.3 cost, 0.2 latency, each min-max normalised) puts
        Haiku first (Sonnet and the small model tie behind it)
      - ties keep catalog order (``sonnet@use1`` before ``sonnet@usw2``)

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        slo: The objective.
        first: The endpoint ranked first.
        last: The endpoint ranked last.

    """
    ordered, _ = await _rank(_catalog(catalog_raw), slo=slo, route=_WHOLE)

    assert ordered[0] == first
    if last is not None:
        assert ordered[-1] == last
    assert ordered.index("anthropic/sonnet@use1") < ordered.index("anthropic/sonnet@usw2")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("slo", "route", "first"),
    [
        ("cost", _FAST, "anthropic/haiku@use1"),
        ("quality", _FAST, "anthropic/haiku@use1"),
        ("cost", _ANSWER, "anthropic/haiku@use1"),
        ("quality", _ANSWER, "anthropic/sonnet@use1"),
        ("cost", _GEN, "anthropic/sonnet@use1"),
        ("latency", _GEN, "anthropic/sonnet@use1"),
    ],
)
async def test_cost_aware_ranks_the_routes_tier_first(
    catalog_raw: dict[str, object], slo: str, route: Route, first: str
) -> None:
    """Test that the route's own models lead, ordered by the objective among themselves.

    **Why this test is important:**
      - A route names the models that should serve it (``default_model``, then
        ``preferred``). Ranking the whole catalog by the objective alone sends every
        route to one model: the cheapest under ``cost``, so a synthesis lands on the
        fast tier, and the strongest under ``quality``, so a quick rewrite pays for the
        dearest model.

    **What it tests:**
      - a route whose tier is Haiku leads with Haiku under ``cost`` and ``quality``,
        although the small model is cheaper and Sonnet is stronger
      - a route whose tier is Sonnet then Haiku orders those two by the objective:
        Haiku under ``cost``, Sonnet under ``quality``
      - a route whose tier is Sonnet leads with Sonnet even under ``cost`` and
        ``latency``, where the small model scores best
      - the models outside the tier stay in the order, after the tier, as fallbacks

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        slo: The objective.
        route: The route ranked.
        first: The endpoint ranked first.

    """
    ordered, _ = await _rank(_catalog(catalog_raw), slo=slo, route=route)

    tier = {route.default_model, *route.preferred}
    in_tier = [key.split("@")[0] in tier for key in ordered]
    assert ordered[0] == first
    assert in_tier == sorted(in_tier, reverse=True), ordered
    assert len(ordered) == len(_catalog(catalog_raw).refs)


@pytest.mark.asyncio
async def test_cost_aware_drops_candidates_over_hard_caps(
    catalog_raw: dict[str, object],
) -> None:
    """Test that hard caps drop candidates outright and an empty result is forbidden.

    **Why this test is important:**
      - A cap is a tenant's promise of what a request may cost; ranking an over-cap model
        last would still call it once the others fail.

    **What it tests:**
      - a $0.01 cost cap drops both Sonnet endpoints (est. $0.018) as ``over_cap``
      - a 300 ms latency cap with the cost cap drops everything but the small model
      - caps that drop every candidate raise ``FORBIDDEN``

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    """
    catalog = _catalog(catalog_raw)

    ordered, rejections = await _rank(
        catalog, policy=RoutingPolicy(max_cost_per_request=Decimal("0.01"))
    )
    tight, _ = await _rank(
        catalog,
        policy=RoutingPolicy(max_cost_per_request=Decimal("0.01"), max_latency_ms=300),
    )

    assert "anthropic/sonnet@use1" not in ordered
    assert rejections["anthropic/sonnet@use1"] == "over_cap"
    assert tight == ["meta/small@local"]
    with pytest.raises(AppError) as caught:
        _ = await _rank(
            catalog, policy=RoutingPolicy(max_cost_per_request=Decimal("0.00001"))
        )
    assert caught.value.code is ErrorCode.FORBIDDEN


@pytest.mark.asyncio
async def test_cost_aware_biases_cheaper_when_near_budget(
    catalog_raw: dict[str, object],
) -> None:
    """Test that a tenant near its budget is routed to cheaper endpoints.

    **Why this test is important:**
      - Spending the last 5% of a budget on the most expensive model ends the month early.

    **What it tests:**
      - a ``quality`` request at 95% of budget puts the cheapest endpoint first, though
        the route's tier is Sonnet alone: budget pressure drops the tier preference
      - at 50% of budget the same request keeps Sonnet first
      - a failing ledger means no bias (fail-open)

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    """
    catalog = _catalog(catalog_raw)
    down = MagicMock(spec=TokenLedger)
    down.usage = AsyncMock(side_effect=RuntimeError("redis down"))
    down.check_budget = AsyncMock(side_effect=RuntimeError("redis down"))

    near, _ = await _rank(catalog, slo="quality", ledger=_ledger("95", "5"))
    far, _ = await _rank(catalog, slo="quality", ledger=_ledger("50", "50"))
    failing, _ = await _rank(catalog, slo="quality", ledger=down)

    assert near[0] == "meta/small@local"
    assert far[0] == "anthropic/sonnet@use1"
    assert failing[0] == "anthropic/sonnet@use1"


@pytest.mark.asyncio
async def test_cost_aware_drops_below_quality_floor_unless_degrade_on_budget(
    catalog_raw: dict[str, object],
) -> None:
    """A route's quality floor drops weak models unless the tenant allows.

    Degrading.

    **Why this test is important:**
      - A synthesis route must not land on a model too weak to answer it, unless the
        tenant chose cost over quality.

    **What it tests:**
      - with ``quality_floor=0.6`` the small model (0.5) is dropped as ``quality_floor``
      - with ``degrade_on_budget`` it is kept

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    """
    catalog = _catalog(catalog_raw)
    route = Route("synthesis", "anthropic/sonnet", quality_floor=0.6)

    strict, rejections = await _rank(catalog, route=route)
    lenient, _ = await _rank(
        catalog, route=route, policy=RoutingPolicy(degrade_on_budget=True)
    )

    assert "meta/small@local" not in strict
    assert rejections["meta/small@local"] == "quality_floor"
    assert "meta/small@local" in lenient


def test_routes_share_the_catalog(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that the fixture routes parse against the fixture catalog.

    A shared setup check.

    **Why this test is important:**
      - The ranker tests reuse the fixture catalog; a drift there would make them vacuous.

    **What it tests:**
      - the ``generate`` route's default is Sonnet

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    assert parse_routes(routes_raw, _catalog(catalog_raw))["generate"].default_model == (
        "anthropic/sonnet"
    )


@pytest.mark.asyncio
async def test_cost_aware_ranks_under_each_requests_own_prices(
    catalog_raw: dict[str, object],
) -> None:
    """Test that one ranker ranks each request under the price table that request carries.

    **Why this test is important:**
      - A remote planner receives its candidates' prices with every request; building a
        new ranker per request to bind them re-reads the config on the hot path, and
        binding one table at boot would rank every tenant under the wrong prices.

    **What it tests:**
      - a ``cost_aware`` ranker built with no table orders by cost under the table passed
        to ``rank_priced``: the small model first under the fixture prices, Haiku first
        once a second table makes Haiku the cheapest, from the same ranker instance (the
        route's tier holds every model, so only the prices decide)

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    """
    catalog = _catalog(catalog_raw)
    ranker = candidate_ranker_from_config({"kind": "cost_aware"})
    cheap_haiku = PriceTable(
        prices={
            "anthropic/sonnet": ModelPrice(
                Decimal("0.003"), Decimal("0.015"), Decimal(0)
            ),
            "anthropic/haiku": ModelPrice(
                Decimal("0.00001"), Decimal("0.00001"), Decimal(0)
            ),
            "meta/small": ModelPrice(Decimal("0.01"), Decimal("0.02"), Decimal(0)),
        },
        version="request",
    )
    route_input = PlanInput(query="q", candidates=catalog.refs, requirements=_REQ)
    ctx = RouteContext(tenant_id="org-1", slo="cost")

    first = await ranker.rank_priced(ctx, _WHOLE, catalog.refs, route_input, _PRICES)
    second = await ranker.rank_priced(ctx, _WHOLE, catalog.refs, route_input, cheap_haiku)

    assert first.ordered[0].key == "meta/small@local"
    assert second.ordered[0].key == "anthropic/haiku@use1"


@pytest.mark.asyncio
async def test_cost_aware_without_a_table_refuses_an_unpriced_rank(
    catalog_raw: dict[str, object],
) -> None:
    """Test that a ranker built without prices refuses ``rank``.

    It has no prices to rank by.

    **Why this test is important:**
      - Ranking by cost with no prices would silently treat every model as unpriced and
        order them by accident; the caller must learn it forgot the table.

    **What it tests:**
      - ``rank`` on a ``cost_aware`` ranker with no construction table raises
        ``AppError(INVALID_INPUT)``

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    """
    catalog = _catalog(catalog_raw)
    ranker = candidate_ranker_from_config({"kind": "cost_aware"})

    with pytest.raises(AppError) as excinfo:
        _ = await ranker.rank(
            RouteContext(),
            _GEN,
            catalog.refs,
            PlanInput(query="q", candidates=catalog.refs),
        )

    assert excinfo.value.code == ErrorCode.INVALID_INPUT


@pytest.mark.asyncio
async def test_cost_aware_prefers_distilled_endpoint_meeting_quality_floor(
    catalog_raw: dict[str, object],
) -> None:
    """Test that a distilled endpoint ranks first only while it meets the route's floor.

    **Why this test is important:**
      - Distillation lowers cost through routing, not code: an evaluated
        student that clears the floor must win, and one that does not must never be
        preferred, even when the tenant lets weak models through.

    **What it tests:**
      - with ``meta/small`` (0.5) distilled and evaluated, a 0.4 floor ranks it first
        under the ``quality`` objective, ahead of Sonnet
      - a 0.6 floor drops it as ``quality_floor``
      - a 0.6 floor with ``degrade_on_budget`` keeps it, but behind Sonnet (no
        preference below the floor)

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    """
    small = cast("dict[str, object]", catalog_raw["meta/small"])
    small.update({"distilled": True, "evaluation": "eval-run-42"})
    catalog = _catalog(catalog_raw)
    meets = Route("generate", "anthropic/sonnet", quality_floor=0.4)
    misses = Route("generate", "anthropic/sonnet", quality_floor=0.6)

    preferred, _ = await _rank(catalog, slo="quality", route=meets)
    strict, rejections = await _rank(catalog, slo="quality", route=misses)
    lenient, _ = await _rank(
        catalog,
        slo="quality",
        route=misses,
        policy=RoutingPolicy(degrade_on_budget=True),
    )

    assert preferred[0] == "meta/small@local"
    assert preferred[1] == "anthropic/sonnet@use1"
    assert rejections["meta/small@local"] == "quality_floor"
    assert "meta/small@local" not in strict
    assert lenient[0] == "anthropic/sonnet@use1"
    assert lenient[-1] == "meta/small@local"


async def _rank_req(
    catalog: ModelCatalog, policy: RoutingPolicy, req: RouteRequirements
) -> list[str]:
    """Rank the catalog for ``req`` under ``policy`` and return the ordered keys.

    Args:
        catalog: The catalog.
        policy: The routing policy.
        req: The call's requirements.

    Returns:
        The ordered keys.

    """
    ranker = candidate_ranker_from_config({"kind": "cost_aware"}, prices=_PRICES)
    result = await ranker.rank(
        RouteContext(tenant_id="org-1"),
        _WHOLE,
        catalog.refs,
        PlanInput(query="q", candidates=catalog.refs, requirements=req, policy=policy),
    )
    return [ref.key for ref in result.ordered]


@pytest.mark.asyncio
async def test_the_cost_cap_prices_the_expected_completion_not_max_tokens(
    catalog_raw: dict[str, object],
) -> None:
    """Test that a cost cap is checked against a realistic call, not the worst case.

    **Why this test is important:**
      - The cap priced the prompt plus the whole ``max_tokens`` budget, so a cap set
        above what real answers cost refused every call.

    **What it tests:**
      - 1,000 prompt tokens, ``max_tokens`` 4,096 and 200 expected completion tokens
        against a $0.005 cap keep Haiku (est. $0.002), which the worst case
        (est. $0.0215) would drop
      - with no expected completion the worst case is priced and Haiku is dropped

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    """
    catalog = _catalog(catalog_raw)
    policy = RoutingPolicy(max_cost_per_request=Decimal("0.005"))

    expected = await _rank_req(
        catalog,
        policy,
        RouteRequirements(
            prompt_tokens=1000, max_tokens=4096, expected_output_tokens=200
        ),
    )
    worst = await _rank_req(
        catalog, policy, RouteRequirements(prompt_tokens=1000, max_tokens=4096)
    )

    assert "anthropic/haiku@use1" in expected
    assert "anthropic/haiku@use1" not in worst


@pytest.mark.asyncio
async def test_a_cap_refusal_names_the_cap_its_scope_and_the_figures(
    catalog_raw: dict[str, object],
) -> None:
    """Test that a refusal by a cap names it, where it was set, and the numbers.

    **Why this test is important:**
      - A cost-cap refusal read as a generic policy denial, so an admin could not see
        that the cap sat below what the cheapest model would cost.

    **What it tests:**
      - a $0.00001 cap set at the workspace: ``cost_cap``, ``workspace``, the cheapest
        estimate ($0.0003, the small model) and the cap
      - a 100 ms latency cap: ``latency_cap`` with the fastest prior (200 ms) and the cap

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    """
    catalog = _catalog(catalog_raw)

    with pytest.raises(RoutingRefusedError) as cost:
        _ = await _rank_req(
            catalog,
            RoutingPolicy(
                max_cost_per_request=Decimal("0.00001"),
                sources={"max_cost_per_request": "workspace"},
            ),
            _REQ,
        )
    with pytest.raises(RoutingRefusedError) as latency:
        _ = await _rank_req(catalog, RoutingPolicy(max_latency_ms=100), _REQ)

    assert cost.value.details == {
        "reason": "cost_cap",
        "scope": "workspace",
        "estimated_cost_usd": "0.0003",
        "cap_usd": "0.00001",
    }
    assert latency.value.details == {
        "reason": "latency_cap",
        "latency_ms": "200",
        "cap_ms": "100",
    }
