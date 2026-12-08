"""The ``local`` route planner: classify, then rank, in process.

The classifier's predicted hard needs (tools, JSON, vision) narrow the candidates before
ranking (``capability``; never to nothing), and its complexity and reasoning need set
the plan's reasoning level: ``high`` for a high-complexity task or one that needs
reasoning, ``low`` for a low-complexity one, else ``medium``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, final

from techai_webutils.clients.model_gateway.routed.filter import drop_unmet_needs
from techai_webutils.core.types.route_classifier import ComplexityLevel
from techai_webutils.core.types.routing import Plan, ReasoningLevel

if TYPE_CHECKING:
    from collections.abc import Mapping

    from techai_webutils.core.interfaces.model_gateway import RouteContext
    from techai_webutils.core.interfaces.routing import CandidateRanker, RouteClassifier
    from techai_webutils.core.types.routing import Classification, PlanInput, Route


@final
class LocalPlanner:
    """Plans by running the injected classifier and ranker.

    They run over the filtered candidates.
    """

    def __init__(
        self,
        classifier: RouteClassifier,
        ranker: CandidateRanker,
        routes: Mapping[str, Route],
    ) -> None:
        """Bind the stages and the parsed routes.

        Args:
            classifier: Picks the call's route.
            ranker: Orders the route's candidates.
            routes: The parsed routes.

        """
        self._classifier = classifier
        self._ranker = ranker
        self._routes = routes

    async def plan(self, ctx: RouteContext, route_input: PlanInput) -> Plan:
        """Classify the query into a route, then rank the candidates for it.

        Args:
            ctx: The request's routing context.
            route_input: The request's size and requirements.

        Returns:
            The plan.

        """
        classified = await self._classifier.classify(
            ctx, route_input.query, embedding=route_input.embedding
        )
        candidates, unmet = drop_unmet_needs(
            route_input.candidates, classified.requirements
        )
        ranked = await self._ranker.rank(
            ctx, self._routes[classified.route], candidates, route_input
        )
        return Plan(
            route=classified.route,
            confidence=classified.confidence,
            ordered=ranked.ordered,
            decider="local",
            reason="classifier_degraded" if classified.degraded else "planned",
            rejections={**unmet, **ranked.rejections},
            reasoning_level=_reasoning_level(classified),
            requirements=classified.requirements,
            teacher_pending=classified.teacher_pending,
            shadow_classification=classified.shadow,
        )


def _reasoning_level(classified: Classification) -> ReasoningLevel:
    """Return the reasoning level the classification calls for.

    Args:
        classified: The classifier's answer.

    Returns:
        ``high`` for a high-complexity task or a reasoning need, ``low`` for a
        low-complexity one, else ``medium``.

    """
    if classified.requirements.reasoning or classified.complexity == ComplexityLevel.HIGH:
        return ReasoningLevel.HIGH
    if classified.complexity == ComplexityLevel.LOW:
        return ReasoningLevel.LOW
    return ReasoningLevel.MEDIUM
