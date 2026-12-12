"""The ``analytics`` route-decision sink: one ``route_decisions`` fact per decision.

Dims carry who and what (route, model, endpoint, decider, mode, reason, outcome, served
rank, the ranker and classifier versions, the shadow classifier's class and version,
shadow, a shadow's ``agreed``, step, and the ``workspace`` — plus ``team`` and ``user``
when the context names them, for cost attribution); measures carry how much (attempts,
tokens in and out, confidence, latency, the ranker's selection propensity, and the time
to first token, the estimated and actual cost and a shadow's cost delta when known).
Publishing goes through the injected ``FactPublisher``, which never blocks.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, final

from techai_webutils.core.types.fact import Fact

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.fact_publisher import FactPublisher
    from techai_webutils.core.interfaces.model_gateway import RouteContext, RouteDecision
    from techai_webutils.core.interfaces.routing import RouteDecisionSink

CUBE = "route_decisions"
"""The analytics cube route decisions land in."""


@final
class AnalyticsRouteDecisionSink:
    """Publishes each decision as a ``route_decisions`` fact."""

    def __init__(self, facts: FactPublisher, *, environment: str = "") -> None:
        """Bind the fact publisher and the environment the facts are stamped with.

        Args:
            facts: Publishes each decision as a fact.
            environment: The deployment environment each fact names (an ``environment``
                dim); empty adds none.

        """
        self._facts = facts
        self._environment = environment

    def record(self, decision: RouteDecision, ctx: RouteContext) -> None:
        """Publish ``decision`` as one fact under ``ctx``'s tenant.

        Args:
            decision: How the gateway routed the call.
            ctx: The request's routing context.

        """
        measures: dict[str, float] = {
            "attempts": float(len(decision.attempts)),
            "tokens": float(decision.tokens),
            "tokens_in": float(decision.tokens_in),
            "tokens_out": float(decision.tokens_out),
            "confidence": decision.confidence,
            "latency_ms": float(decision.latency_ms),
            "selection_propensity": decision.selection_propensity,
        }
        if decision.estimated_cost is not None:
            measures["estimated_cost"] = float(decision.estimated_cost)
        if decision.actual_cost is not None:
            measures["actual_cost"] = float(decision.actual_cost)
        if decision.ttft_ms is not None:
            measures["ttft_ms"] = float(decision.ttft_ms)
        if decision.cost_delta is not None:
            measures["cost_delta"] = float(decision.cost_delta)
        dims = {
            "route": decision.route,
            "model_id": decision.model_id,
            "endpoint": decision.endpoint,
            "decider": decision.decider,
            "mode": decision.mode,
            "reason": decision.reason,
            "outcome": decision.outcome,
            "served_rank": str(decision.served_rank),
            "ranker_version": decision.ranker_version,
            "classifier_version": decision.classifier_version,
            "shadow_task_class": decision.shadow_task_class,
            "shadow_classifier_version": decision.shadow_classifier_version,
            "shadow": "true" if decision.shadow else "false",
            "workspace": ctx.workspace_id,
            "step": ctx.step,
        }
        dims |= {
            key: value
            for key, value in (
                ("endpoint_model", decision.endpoint_model),
                ("price_basis", decision.price_basis),
                ("environment", self._environment),
            )
            if value
        }
        if decision.agreed is not None:
            dims["agreed"] = "true" if decision.agreed else "false"
        if ctx.team_id:
            dims["team"] = ctx.team_id
        if ctx.user_id:
            dims["user"] = ctx.user_id
        fact = Fact(
            cube=CUBE,
            org_id=ctx.tenant_id,
            ts=datetime.now(UTC),
            dims=dims,
            measures=measures,
            idempotency_key=str(uuid.uuid4()),
        )
        self._facts.publish([fact])


if TYPE_CHECKING:
    _INTERFACE_CHECK: type[RouteDecisionSink] = AnalyticsRouteDecisionSink
