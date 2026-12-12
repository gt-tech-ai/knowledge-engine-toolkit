"""``StepBoundClassifier``: a step-bound route plans under its own route, never another.

A route marked ``step_bound`` (``Route.step_bound``) is a step whose task class is fixed
by the step itself (a rewrite, a title, a compression), whatever the query reads like.
This wrapper answers such a step with its own route at full confidence and never calls
the wrapped classifier, so a learned classifier queues no teacher job for it either.
Every other step goes to the wrapped classifier untouched.

It is a decorator of the classifier, not a ``RouteClassifierKind``: it composes over any
kind, and ``route_classifier_from_config`` applies it when a route asks. The route name
is the step name, as for the ``stub`` kind; it is distinct from an admin's model pin
(``RoutingPolicy.pins``), which skips the plan and names a model.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast, final

from techai_webutils.core.types.routing import Classification

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from techai_webutils.core.interfaces.model_gateway import RouteContext
    from techai_webutils.core.interfaces.routing import RouteClassifier
    from techai_webutils.core.types.route_classifier import QueryEmbedding


@final
class StepBoundClassifier:
    """Answers a step-bound step with its own route; delegates every other step."""

    def __init__(self, inner: RouteClassifier, bound: frozenset[str]) -> None:
        """Bind the wrapped classifier and the step-bound route names.

        Args:
            inner: The classifier every other step goes to.
            bound: The routes (named as their step) that are step-bound.

        """
        self._inner = inner
        self._bound = bound

    async def classify(
        self,
        ctx: RouteContext,
        query: str,
        *,
        embedding: QueryEmbedding | None = None,
    ) -> Classification:
        """Return the step's own route when it is step-bound, else the inner's answer.

        Args:
            ctx: The request's routing context.
            query: The text being routed (unused for a step-bound step).
            embedding: The query's embedding, when computed (unused likewise).

        Returns:
            The step's route at confidence 1.0, or the inner classifier's answer.

        """
        if ctx.step in self._bound:
            return Classification(route=ctx.step, confidence=1.0, classifier="step_bound")
        return await self._inner.classify(ctx, query, embedding=embedding)

    async def warm(self) -> None:
        """Warm the inner classifier when it has something to warm."""
        await self._forward("warm")

    async def drain(self) -> None:
        """Wait for the inner classifier's background work, when it has any."""
        await self._forward("drain")

    async def aclose(self) -> None:
        """Stop the inner classifier's background work, when it has any."""
        await self._forward("aclose")

    async def _forward(self, name: str) -> None:
        """Call the inner classifier's lifecycle method ``name`` if it has one.

        Args:
            name: ``warm``, ``drain`` or ``aclose``.

        """
        method = getattr(self._inner, name, None)
        if method is not None:
            await cast("Callable[[], Awaitable[None]]", method)()
