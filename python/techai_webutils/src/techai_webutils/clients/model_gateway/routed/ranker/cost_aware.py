"""The ``cost_aware`` ranker: order candidates by an objective, within hard caps.

The objective is the request's ``slo``, else the tenant policy's ``objective``, else the
gateway's default: ``cost`` (estimated request cost from the price table: the one bound at
construction for ``rank``, the call's own for ``rank_priced``; unpriced sorts last),
``latency`` (time-to-first-token prior), ``quality`` (the model's score for the route's
task class, else its flat quality prior) or ``balanced`` (a weighted sum of the three,
each normalised to ``[0, 1]`` across the candidates). Ties keep catalog order. Every
quality comparison below reads the same per-class score.

- **Hard caps** drop, never demote: a candidate over ``max_cost_per_request`` or
  ``max_latency_ms`` is rejected as ``over_cap``; when the caps drop everything the
  request is refused (``RoutingRefusedError``, ``FORBIDDEN``), never an over-cap call.
  The cost cap prices the prompt plus the expected completion
  (``RouteRequirements.priced_output_tokens``), not the worst case ``max_tokens``. The
  refusal names the stage that removed the last candidate (the cost cap, then the
  latency cap, then the quality floor), the scope node that set it, and for a cap the
  cheapest (or fastest) candidate's figure against the cap.
- **Quality floor:** a candidate below the route's ``quality_floor`` is rejected as
  ``quality_floor`` unless the policy sets ``degrade_on_budget``.
- **Distilled first:** a distilled endpoint (an evaluated student) that meets
  the route's quality floor ranks ahead of every other kept candidate, whatever the
  objective; one kept below the floor (``degrade_on_budget``) gets no preference.
- **Route tier first:** the route's own models (``default_model``, then ``preferred``)
  rank ahead of every other kept candidate, ordered among themselves by the objective;
  the rest of the catalog follows as fallbacks, ordered the same way. The objective
  trades cost for quality inside the tier the route asked for, so ``cost`` never sends a
  synthesis to the fast tier's model and ``quality`` never sends a rewrite to the
  dearest one. A distilled endpoint that meets the floor still ranks first.
- **Budget bias:** when the tenant has used ``near_budget_ratio`` of its cost budget (the
  injected ledger's month usage against usage + remaining), the objective becomes
  ``cost`` and the tier preference is dropped, so the cheapest kept candidate leads
  whatever tier it serves. A ledger error means no bias (fail-open).
"""

from __future__ import annotations

from decimal import Decimal
from types import MappingProxyType
from typing import TYPE_CHECKING, final

from techai_webutils.core.errors import AppError, ErrorCode, RoutingRefusedError
from techai_webutils.core.interfaces.token_ledger import Period, UsageScope
from techai_webutils.core.types.routing import RankResult, RefusalRule
from techai_webutils.foundation.logger import get_logger
from techai_webutils.foundation.tokens.cost import estimate_cost

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from techai_webutils.core.interfaces.model_gateway import RouteContext
    from techai_webutils.core.interfaces.token_ledger import TokenLedger
    from techai_webutils.core.types.routing import CatalogEndpointRef, PlanInput, Route
    from techai_webutils.foundation.tokens.cost import PriceTable

logger = get_logger(__name__)

RANKER_VERSION = "cost_aware"
"""Stamped on every order this ranker makes (deterministic: propensity 1.0)."""

_RANK_TOKEN_FLOOR = 1_000
"""Token count the cost score assumes at least, per direction (caps use the real
estimate)."""

DEFAULT_WEIGHTS: Mapping[str, float] = MappingProxyType({
    "quality": 0.5,
    "cost": 0.3,
    "latency": 0.2,
})
"""The ``balanced`` objective's weights."""


def _normalised(values: Sequence[float], *, higher_is_better: bool) -> list[float]:
    """Scale ``values`` to ``[0, 1]`` with 1 the best (all equal → all 1).

    Args:
        values: The raw scores.
        higher_is_better: Whether a higher raw score is better.

    Returns:
        The scaled values.

    """
    low, high = min(values), max(values)
    if high == low:
        return [1.0] * len(values)
    return [
        ((v - low) if higher_is_better else (high - v)) / (high - low) for v in values
    ]


def _plain(amount: Decimal | None) -> str:
    """Return ``amount`` in plain notation without trailing zeros (``0.0003``).

    Args:
        amount: A dollar amount; ``None`` is empty.

    Returns:
        The amount as text.

    """
    return "" if amount is None else f"{amount.normalize():f}"


@final
class CostAwareRanker:
    """Ranks candidates by cost, latency, quality or a blend, within the tenant's caps."""

    def __init__(
        self,
        prices: PriceTable | None = None,
        *,
        ledger: TokenLedger | None = None,
        default_slo: str = "quality",
        near_budget_ratio: float = 0.8,
        weights: Mapping[str, float] = DEFAULT_WEIGHTS,
    ) -> None:
        """Bind the optional price table and ledger and the ranking defaults.

        Without ``prices`` the ranker ranks only through ``rank_priced``.

        Args:
            prices: Prices each model's tokens; ``None`` ranks without cost.
            ledger: Reads the tenant's spend; ``None`` never counts it near budget.
            default_slo: The objective when neither request nor policy names one.
            near_budget_ratio: The share of the budget past which cost dominates.
            weights: Each objective's weight per signal.

        """
        self._prices = prices
        self._ledger = ledger
        self._default_slo = default_slo
        self._near_budget_ratio = near_budget_ratio
        self._weights = weights

    async def _near_budget(self, ctx: RouteContext) -> bool:
        """Return whether the tenant has used ``near_budget_ratio`` of its cost budget.

        Args:
            ctx: The call's route context.

        Returns:
            Whether the tenant has used ``near_budget_ratio`` of its cost budget.

        """
        if self._ledger is None or not ctx.tenant_id:
            return False
        scope = UsageScope(org_id=ctx.tenant_id, workspace_id=ctx.workspace_id or None)
        try:
            decision = await self._ledger.check_budget(scope)
            used = (await self._ledger.usage(scope, Period.MONTHLY)).cost_usd
        except Exception:
            logger.exception("near_budget failed")
            return False
        if decision.remaining_cost_usd is None:
            return False
        limit = used + decision.remaining_cost_usd
        return limit > 0 and used / limit >= Decimal(str(self._near_budget_ratio))

    @staticmethod
    def _estimate(
        ref: CatalogEndpointRef,
        route_input: PlanInput,
        prices: PriceTable,
        *,
        floor: int = 0,
    ) -> Decimal | None:
        """Return ``ref``'s estimated cost for this request (``None`` when unpriced).

        ``floor`` raises each token count to at least that many, so a request whose size
        is unknown (no ``max_tokens``, a tiny prompt) still ranks by relative price
        instead of tying at zero.

        Args:
            ref: The endpoint.
            route_input: The plan's input: the query, its requirements and the step.
            prices: Prices each model's tokens.
            floor: The fewest output tokens to price.

        Returns:
            ``ref``'s estimated cost for this request (``None`` when unpriced).

        """
        req = route_input.requirements
        return estimate_cost(
            ref.model_id,
            prices,
            input_tokens=max(req.prompt_tokens, floor),
            output_tokens=max(req.priced_output_tokens, floor),
        )

    def _over_cost(
        self, ref: CatalogEndpointRef, route_input: PlanInput, prices: PriceTable
    ) -> bool:
        """Return whether ``ref``'s estimated cost is over the policy's cost cap.

        Args:
            ref: The endpoint.
            route_input: The plan's input: the query, its requirements and the step.
            prices: Prices each model's tokens.

        Returns:
            Whether a cap is set and ``ref``'s priced estimate exceeds it.

        """
        cap = route_input.policy.max_cost_per_request
        estimate = self._estimate(ref, route_input, prices)
        return cap is not None and estimate is not None and estimate > cap

    def _refusal(
        self,
        route: Route,
        candidates: Sequence[CatalogEndpointRef],
        route_input: PlanInput,
        prices: PriceTable,
    ) -> tuple[RefusalRule, str, dict[str, str]]:
        """Return the stage that removed the last candidate, its scope and its figures.

        Args:
            route: The call's route.
            candidates: The endpoints that passed the filter.
            route_input: The plan's input: the query, its requirements and the step.
            prices: Prices each model's tokens.

        Returns:
            The cost cap (with the cheapest estimate and the cap), else the latency cap
            (the fastest prior and the cap), else the route's quality floor; each with
            the scope node that set it.

        """
        policy = route_input.policy
        left = [
            ref for ref in candidates if not self._over_cost(ref, route_input, prices)
        ]
        if not left:
            estimates = [self._estimate(ref, route_input, prices) for ref in candidates]
            cheapest = min(e for e in estimates if e is not None)
            return (
                RefusalRule.COST_CAP,
                policy.source_of("max_cost_per_request"),
                {
                    "estimated_cost_usd": _plain(cheapest),
                    "cap_usd": _plain(policy.max_cost_per_request),
                },
            )
        cap_ms = policy.max_latency_ms
        within = [ref for ref in left if cap_ms is None or ref.ttft_ms <= cap_ms]
        if not within:
            fastest = min(ref.ttft_ms for ref in left)
            return (
                RefusalRule.LATENCY_CAP,
                policy.source_of("max_latency_ms"),
                {"latency_ms": str(fastest), "cap_ms": str(cap_ms)},
            )
        return RefusalRule.QUALITY_FLOOR, "", {"route": route.name}

    def _rejection(
        self,
        ref: CatalogEndpointRef,
        route: Route,
        route_input: PlanInput,
        prices: PriceTable,
    ) -> str | None:
        """Return why ``ref`` is dropped (``over_cap``, ``quality_floor``), or ``None``.

        Args:
            ref: The endpoint.
            route: The call's route.
            route_input: The plan's input: the query, its requirements and the step.
            prices: Prices each model's tokens.

        Returns:
            Why ``ref`` is dropped (``over_cap``, ``quality_floor``).

        """
        policy = route_input.policy
        if self._over_cost(ref, route_input, prices) or (
            policy.max_latency_ms is not None and ref.ttft_ms > policy.max_latency_ms
        ):
            return "over_cap"
        if (
            ref.quality_for(route.name) < route.quality_floor
            and not policy.degrade_on_budget
        ):
            return "quality_floor"
        return None

    def _scores(
        self,
        objective: str,
        kept: Sequence[tuple[CatalogEndpointRef, float]],
        route_input: PlanInput,
        prices: PriceTable,
    ) -> list[float]:
        """Return each candidate's score under ``objective`` (higher is better).

        Args:
            objective: The ranking objective.
            kept: The candidates still in the running, each with its quality for the
                route's task class.
            route_input: The plan's input: the query, its requirements and the step.
            prices: Prices each model's tokens.

        Returns:
            Each candidate's score under ``objective`` (higher is better).

        """
        estimates = [
            self._estimate(ref, route_input, prices, floor=_RANK_TOKEN_FLOOR)
            for ref, _ in kept
        ]
        worst = max((e for e in estimates if e is not None), default=Decimal(0))
        costs = [float(e if e is not None else worst + 1) for e in estimates]
        cost = _normalised(costs, higher_is_better=False)
        latency = _normalised([float(r.ttft_ms) for r, _ in kept], higher_is_better=False)
        quality = _normalised([q for _, q in kept], higher_is_better=True)
        if objective == "cost":
            return cost
        if objective == "latency":
            return latency
        if objective == "balanced":
            w = self._weights
            return [
                w.get("quality", 0) * q + w.get("cost", 0) * c + w.get("latency", 0) * t
                for q, c, t in zip(quality, cost, latency, strict=True)
            ]
        return quality

    async def rank(
        self,
        ctx: RouteContext,
        route: Route,
        candidates: Sequence[CatalogEndpointRef],
        route_input: PlanInput,
    ) -> RankResult:
        """Return the candidates within the caps, best first, under the bound price table.

        Args:
            ctx: The request's routing context.
            route: The route being planned.
            candidates: The endpoints the policy filter allowed.
            route_input: The request's size and requirements.

        Returns:
            The candidates within the caps, best first, under the bound price table.

        Raises:
            AppError: ``INVALID_INPUT`` when the ranker was built without a price table;
                ``FORBIDDEN`` when the caps and floor drop every candidate.

        """
        if self._prices is None:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                "cost_aware ranker has no price table; rank with rank_priced",
            )
        return await self.rank_priced(ctx, route, candidates, route_input, self._prices)

    async def rank_priced(
        self,
        ctx: RouteContext,
        route: Route,
        candidates: Sequence[CatalogEndpointRef],
        route_input: PlanInput,
        prices: PriceTable,
    ) -> RankResult:
        """Return the candidates within the caps, best first, costed from ``prices``.

        Args:
            ctx: The call's route context.
            route: The call's route.
            candidates: The endpoints that passed the filter.
            route_input: The plan's input: the query, its requirements and the step.
            prices: Prices each model's tokens.

        Returns:
            The candidates within the caps, best first, costed from ``prices``.

        Raises:
            RoutingRefusedError: ``FORBIDDEN`` when the caps and floor drop every
                candidate, naming the stage that removed the last one.

        """
        rejections: dict[str, str] = {}
        kept: list[CatalogEndpointRef] = []
        for ref in candidates:
            reason = self._rejection(ref, route, route_input, prices)
            if reason is None:
                kept.append(ref)
            else:
                rejections[ref.key] = reason
        if not kept:
            rule, scope, facts = self._refusal(route, candidates, route_input, prices)
            msg = f"routing caps allow no endpoint ({rule})"
            raise RoutingRefusedError(
                msg,
                rule=rule,
                scope=scope,
                facts=facts,
            )
        objective = ctx.slo or route_input.policy.objective or self._default_slo
        tier: frozenset[str] = frozenset((route.default_model, *route.preferred))
        if await self._near_budget(ctx):
            objective, tier = "cost", frozenset[str]()
        scored = [(ref, ref.quality_for(route.name)) for ref in kept]
        scores = self._scores(objective, scored, route_input, prices)
        order = sorted(
            range(len(kept)),
            key=lambda i: (
                not (kept[i].distilled and scored[i][1] >= route.quality_floor),
                kept[i].model_id not in tier,
                -scores[i],
            ),
        )
        return RankResult(
            ordered=tuple(kept[i] for i in order),
            rejections=MappingProxyType(rejections),
            version=RANKER_VERSION,
        )
