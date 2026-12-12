"""Unit tests for step-bound routes: a step that names one plans under it, always."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from techai_webutils.clients.model_gateway.routed.catalog import (
    ModelCatalog,
    parse_routes,
)
from techai_webutils.clients.model_gateway.routed.classifier import (
    route_classifier_from_config,
)
from techai_webutils.clients.model_gateway.routed.classifier.step_bound import (
    StepBoundClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.stub import (
    StubRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.planner import (
    route_planner_from_config,
)
from techai_webutils.clients.model_gateway.routed.planner.builder import (
    RoutePlannerDependencies,
)
from techai_webutils.clients.model_gateway.routed.planner.local import LocalPlanner
from techai_webutils.clients.model_gateway.routed.ranker import (
    candidate_ranker_from_config,
)
from techai_webutils.core.interfaces.embedding import EmbeddingProvider, EmbeddingResult
from techai_webutils.core.interfaces.model_gateway import RouteContext
from techai_webutils.core.interfaces.routing import RouteClassifier, RouteTransport
from techai_webutils.core.types.routing import Classification, PlanInput

_VECTORS = {
    "what is x": [1.0, 0.0],
    "define y": [0.9, 0.1],
    "lookup-ish": [0.95, 0.05],
}
_REWRITE = RouteContext(step="rewrite")
_GENERATE = RouteContext(step="generate")
_MODEL = {
    "capabilities": {"context_tokens": 100_000, "max_output": 4096},
    "quality": 0.5,
    "ttft_ms": 500,
    "endpoints": [{"name": "e", "llm": {"kind": "stub", "model": "m"}}],
}
_CATALOG = ModelCatalog.from_mapping({"m/a": _MODEL, "m/b": _MODEL}, priced_ids=None)
_ROUTES = parse_routes(
    {
        "lookup": {
            "default_model": "m/a",
            "exemplars": ["what is x", "define y"],
            "threshold": 0.9,
        },
        "rewrite": {"default_model": "m/b", "step_bound": True},
        "generate": {"default_model": "m/a"},
    },
    _CATALOG,
)


def _embedding() -> MagicMock:
    """Return a mocked embedder answering the controlled vectors.

    Returns:
        A mocked embedder: every text embeds to its entry in ``_VECTORS``.

    """

    async def embed(text: str, *, input_type: str = "document") -> EmbeddingResult:
        del input_type
        await asyncio.sleep(0)
        return EmbeddingResult(embedding=_VECTORS[text], model="m", token_count=0)

    async def embed_batch(
        texts: list[str], *, input_type: str = "document"
    ) -> list[EmbeddingResult]:
        return [await embed(text, input_type=input_type) for text in texts]

    provider = MagicMock(spec=EmbeddingProvider)
    provider.embed = AsyncMock(side_effect=embed)
    provider.embed_batch = AsyncMock(side_effect=embed_batch)
    return provider


def test_a_step_bound_route_parses_and_defaults_to_false() -> None:
    """Test that ``step_bound`` is read from a route and is off when absent.

    **Why this test is important:**
      - The flag is the only thing that exempts a step from the classifier; an absent flag
        must leave every existing route classified as before.

    **What it tests:**
      - ``rewrite`` (``step_bound: true``) parses as step-bound, the other routes do not
    """
    assert {name: route.step_bound for name, route in _ROUTES.items()} == {
        "lookup": False,
        "rewrite": True,
        "generate": False,
    }


@pytest.mark.asyncio
async def test_a_step_bound_step_never_reaches_the_inner_classifier() -> None:
    """Test the wrapper's one rule and its pass-through of everything else.

    **Why this test is important:**
      - A classifier that answers a rewrite step with ``lookup`` plans the rewrite on the
        lookup route's model; the step must plan under its own route, whatever the
        classifier would have said.

    **What it tests:**
      - a step-bound step answers its own route at confidence 1.0, classifier
        ``step_bound``, and the inner classifier is not awaited
      - any other step returns the inner's answer untouched
      - being unreachable for a step-bound step, an inner learned classifier queues no
        teacher job for it (the teacher runs only inside the inner's ``classify``)
      - ``warm`` and ``aclose`` reach an inner that has them
    """
    answer = Classification(route="lookup", confidence=0.8)
    classify, warm, aclose = AsyncMock(return_value=answer), AsyncMock(), AsyncMock()
    inner = MagicMock(spec=RouteClassifier)
    inner.classify, inner.warm, inner.aclose = classify, warm, aclose
    bound = StepBoundClassifier(inner, frozenset({"rewrite"}))

    pinned = await bound.classify(_REWRITE, "q")
    other = await bound.classify(_GENERATE, "q")
    await bound.warm()
    await bound.aclose()

    assert pinned == Classification(route="rewrite", confidence=1.0)
    assert pinned.classifier == "step_bound"
    assert other is answer
    classify.assert_awaited_once()
    warm.assert_awaited_once_with()
    aclose.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_the_builder_and_local_planner_plan_a_step_bound_step_under_it() -> None:
    """Test the rule through the config factory and the planner the gateway builds.

    **Why this test is important:**
      - The product runs the embedding classifier over exemplars; a rewrite query that
        reads like a lookup is exactly the request the collapse sent to the wrong model.

    **What it tests:**
      - with the ``embedding`` kind and a query scoring ``lookup`` above its threshold,
        the ``generate`` step still plans under ``lookup`` while the step-bound
        ``rewrite`` step plans under ``rewrite`` on ``m/b``
      - no route is step-bound: the factory returns the classifier unwrapped
    """
    classifier = route_classifier_from_config(
        {"kind": "embedding"},
        route_names=frozenset(_ROUTES),
        default_route="generate",
        routes=_ROUTES,
        embedding=_embedding(),
    )
    await classifier.warm()
    planner = LocalPlanner(classifier, candidate_ranker_from_config({}), _ROUTES)
    request = PlanInput(query="lookup-ish", candidates=_CATALOG.refs)

    generated = await planner.plan(_GENERATE, request)
    rewritten = await planner.plan(_REWRITE, request)
    plain = route_classifier_from_config(
        {},
        route_names=frozenset({"generate"}),
        default_route="generate",
        routes={"generate": _ROUTES["generate"]},
    )

    assert generated.route == "lookup"
    assert (rewritten.route, rewritten.confidence) == ("rewrite", 1.0)
    assert next(ref.model_id for ref in rewritten.ordered) == "m/b"
    assert isinstance(plain, StubRouteClassifier)


@pytest.mark.asyncio
async def test_the_overlord_plans_a_step_bound_step_locally_without_asking() -> None:
    """Test that the remote planner is not asked for a step the route binds.

    **Why this test is important:**
      - The overlord decides the route itself; without this a step-bound step would still
        be re-classified by the remote planner and could land on another route's model.

    **What it tests:**
      - through ``route_planner_from_config`` with the ``overlord`` kind, the step-bound
        ``rewrite`` step plans under ``rewrite`` from the local planner, the transport is
        never called, and the plan is decided by ``local``
    """
    route = AsyncMock()
    transport = MagicMock(spec=RouteTransport)
    transport.route = route
    classifier = route_classifier_from_config(
        {},
        route_names=frozenset(_ROUTES),
        default_route="generate",
        routes=_ROUTES,
    )
    planner = route_planner_from_config(
        {"kind": "overlord", "overlord": {"target": "overlord:50051"}},
        RoutePlannerDependencies(
            classifier=classifier,
            ranker=candidate_ranker_from_config({}),
            routes=_ROUTES,
            planner_deps={"transport": transport},
        ),
    )

    plan = await planner.plan(_REWRITE, PlanInput(query="q", candidates=_CATALOG.refs))

    assert (plan.route, plan.decider) == ("rewrite", "local")
    route.assert_not_awaited()
