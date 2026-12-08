"""``StickyRoutePlanner``: keeps a conversation on its plan between turns.

A decorator over the live ``RoutePlanner``, applied by the gateway when the plan cache is
not ``noop``. For a call with a ``conversation_id`` it:

1. classifies the query with the live classifier (the key's task class);
2. looks up ``PlanCacheKey(org, workspace, conversation, class, requirements hash,
   policy version)``, so a different class, different needs or a changed policy re-plans;
3. on a hit, maps the stored endpoint keys back onto this call's candidates (the policy
   filter already ran, so an endpoint it now refuses is dropped) and returns the plan
   with reason ``sticky`` without calling the inner planner; a hit whose endpoints are
   all gone is a miss;
4. on a miss, plans with the inner planner and stores the plan, except a provisional one
   (``teacher_pending``, a fail-open or a degraded classification), which is served but
   never stored.

A call without a ``conversation_id`` goes straight to the inner planner. Lookups are
counted ``routed_plan_cache_total{result=hit|miss|skipped_provisional}``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, final, override

from techai_webutils.core.interfaces.routing import RoutePlanner
from techai_webutils.core.types.routing import (
    Plan,
    PlanCacheKey,
    StickyPlan,
    requirements_hash,
)

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.metrics import MetricCounter
    from techai_webutils.core.interfaces.model_gateway import RouteContext
    from techai_webutils.core.interfaces.routing import RouteClassifier, RoutePlanCache
    from techai_webutils.core.types.routing import CatalogEndpointRef, PlanInput

STICKY = "sticky"
"""The reason a plan served from the cache carries."""

_PROVISIONAL_REASONS = frozenset({"planner_fail_open", "classifier_degraded"})
"""Plan reasons that mark a stand-in plan, served but never stored."""


@final
class StickyRoutePlanner(RoutePlanner):
    """Serves a conversation's stored plan, or plans and stores it."""

    def __init__(
        self,
        inner: RoutePlanner,
        *,
        classifier: RouteClassifier,
        cache: RoutePlanCache,
        counter: MetricCounter | None = None,
    ) -> None:
        """Bind the inner planner, the classifier that keys the cache, and the cache.

        Args:
            inner: The live planner.
            classifier: Classifies the query into the key's task class.
            cache: Where plans are stored.
            counter: ``routed_plan_cache_total``; ``None`` counts nothing.

        """
        self._inner = inner
        self._classifier = classifier
        self._cache = cache
        self._counter = counter

    @override
    async def plan(self, ctx: RouteContext, route_input: PlanInput) -> Plan:
        """Return the stored plan, or a fresh one (stored unless provisional).

        Args:
            ctx: The request's routing context.
            route_input: The query, the filtered candidates, the needs and the policy.

        Returns:
            The plan.

        """
        if not ctx.conversation_id:
            return await self._inner.plan(ctx, route_input)
        classification = await self._classifier.classify(ctx, route_input.query)
        key = PlanCacheKey(
            org_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            conversation_id=ctx.conversation_id,
            task_class=classification.route,
            requirements_hash=requirements_hash(route_input.requirements),
            policy_version=route_input.policy.version,
        )
        stored = await self._cache.get(key)
        plan = None if stored is None else _rehydrate(stored, route_input.candidates)
        if plan is not None:
            self._count("hit")
            return plan
        self._count("miss")
        plan = await self._inner.plan(ctx, route_input)
        if plan.teacher_pending or plan.reason in _PROVISIONAL_REASONS:
            self._count("skipped_provisional")
            return plan
        await self._cache.put(key, StickyPlan.of(plan))
        return plan

    def _count(self, result: str) -> None:
        """Count one lookup outcome (no-op without a counter).

        Args:
            result: ``hit``, ``miss`` or ``skipped_provisional``.

        """
        if self._counter is not None:
            self._counter.inc(result=result)


def _rehydrate(
    stored: StickyPlan, candidates: tuple[CatalogEndpointRef, ...]
) -> Plan | None:
    """Return ``stored`` over this call's candidates; ``None`` when none survive.

    Args:
        stored: The cached plan.
        candidates: The endpoints the policy filter kept for this call.

    Returns:
        The plan (reason ``sticky``), its endpoints those still among ``candidates``.

    """
    by_key = {ref.key: ref for ref in candidates}
    ordered = tuple(by_key[k] for k in stored.endpoints if k in by_key)
    if not ordered:
        return None
    return Plan(
        route=stored.route,
        confidence=stored.confidence,
        ordered=ordered,
        decider=stored.decider,
        reason=STICKY,
        reasoning_level=stored.reasoning_level,
        context_strategy=stored.context_strategy,
        tools=stored.tools,
        max_cost_usd=stored.max_cost_usd,
        max_latency_ms=stored.max_latency_ms,
    )
