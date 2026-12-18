"""``ShadowRouter`` — plan a request under an alternative configuration, never serve it.

Each live call submits its filtered ``PlanInput`` with the live decision once that is
made; the shadow planner (the ``routed.shadow`` classifier / ranker / planner, the
Overlord included) plans it in a background task and hands a ``shadow=True`` decision to
the recorder, compared with the live one: ``agreed`` when it chose the live first model,
and ``cost_delta``, its first model's estimated cost under the call's size estimate minus
the live one's (``None`` when either is unpriced). No model is called and nothing else is
written. At most ``max_pending`` shadow plans run at once; a submission over that bound is
dropped, so a shadow can never queue behind or delay the live answer. A shadow failure is
swallowed (it is an experiment, not a dependency). ``drain()`` awaits the in-flight plans
at shutdown.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import replace
from typing import TYPE_CHECKING, final

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from decimal import Decimal

    from techai_webutils.core.interfaces.model_gateway import RouteContext, RouteDecision
    from techai_webutils.core.interfaces.routing import RoutePlanner
    from techai_webutils.core.types.routing import Plan, PlanInput, RouteRequirements

    type ShadowRecorder = Callable[[RouteDecision, RouteContext], None]
    """Receives each shadow decision (the gateway's guarded sink call)."""
    type DecisionBuilder = Callable[[Plan, Mapping[str, str]], RouteDecision | None]
    """Turns a shadow plan plus the filter's rejections into its decision."""
    type CostEstimate = Callable[[str, RouteRequirements], Decimal | None]
    """Prices a model under the call's size estimate (``None`` when unpriced)."""


@final
class ShadowRouter:
    """Runs the shadow plan for each live call in bounded background tasks."""

    def __init__(
        self,
        planner: RoutePlanner,
        build: DecisionBuilder,
        record: ShadowRecorder,
        *,
        cost: CostEstimate | None = None,
        max_pending: int = 16,
    ) -> None:
        """Bind the shadow planner, the decision builder, the recorder and the bound.

        Args:
            planner: The shadow planner.
            build: Builds the shadow decision from a plan.
            record: Records the shadow decision.
            cost: Prices the shadow's first model; None leaves it unpriced.
            max_pending: The most shadow plans in flight; more are dropped.

        """
        self._planner = planner
        self._build = build
        self._record = record
        self._cost = cost
        self._max_pending = max_pending
        self._pending: set[asyncio.Task[None]] = set()

    def submit(
        self,
        ctx: RouteContext,
        route_input: PlanInput,
        rejections: Mapping[str, str],
        live: RouteDecision,
    ) -> None:
        """Start a shadow plan for this call, or drop it when ``max_pending`` are running.

        Args:
            ctx: The call's route context.
            route_input: The plan's input: the query, its requirements and the step.
            rejections: Why each filtered-out endpoint was dropped.
            live: The live decision the shadow is compared with.

        """
        if len(self._pending) >= self._max_pending:
            return
        task = asyncio.create_task(self._run(ctx, route_input, rejections, live))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _run(
        self,
        ctx: RouteContext,
        route_input: PlanInput,
        rejections: Mapping[str, str],
        live: RouteDecision,
    ) -> None:
        """Plan, build the shadow decision, compare it and record it; swallow failures.

        Args:
            ctx: The call's route context.
            route_input: The plan's input: the query, its requirements and the step.
            rejections: Why each filtered-out endpoint was dropped.
            live: The live decision the shadow is compared with.

        """
        with contextlib.suppress(Exception):
            plan = await self._planner.plan(ctx, route_input)
            decision = self._build(plan, rejections)
            if decision is not None:
                self._record(self._compared(decision, route_input, live), ctx)

    def _compared(
        self, decision: RouteDecision, route_input: PlanInput, live: RouteDecision
    ) -> RouteDecision:
        """Return the shadow ``decision`` priced and compared with ``live``.

        Args:
            decision: The shadow decision.
            route_input: The plan's input (its size estimate prices the shadow).
            live: The live decision.

        Returns:
            ``decision`` with its estimated cost, ``agreed`` and ``cost_delta``.

        """
        estimated = (
            self._cost(decision.model_id, route_input.requirements)
            if self._cost is not None
            else None
        )
        delta = (
            None
            if estimated is None or live.estimated_cost is None
            else estimated - live.estimated_cost
        )
        return replace(
            decision,
            estimated_cost=estimated,
            agreed=decision.model_id == live.model_id,
            cost_delta=delta,
            policy_commit=live.policy_commit,
        )

    async def drain(self) -> None:
        """Await every in-flight shadow plan."""
        if self._pending:
            _ = await asyncio.gather(*self._pending, return_exceptions=True)
