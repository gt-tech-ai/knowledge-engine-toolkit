"""Config-selected ``RouteClassifier`` factory.

``stub`` and ``embedding`` need no learning; ``distilled``, ``llm`` and ``tiered`` are
built by ``classifier.learned`` (imported lazily) over ``RouteLearningDependencies``.
When any given route is ``step_bound``, the chosen kind is wrapped in a
``StepBoundClassifier`` so those steps plan under their own route.
"""

from __future__ import annotations

import importlib
from enum import StrEnum
from typing import TYPE_CHECKING, TypedDict, Unpack, cast

from techai_webutils.clients.model_gateway.routed.classifier.step_bound import (
    StepBoundClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.stub import (
    StubRouteClassifier,
)
from techai_webutils.core.errors import AppError, AppValueError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from techai_webutils.clients.model_gateway.routed.classifier.embedding import (
        EmbeddingRouteClassifier as _LazyEmbeddingRouteClassifier,
    )
    from techai_webutils.clients.model_gateway.routed.classifier.learned import (
        LearnedBase,
        RouteLearningDependencies,
    )
    from techai_webutils.core.interfaces.embedding import EmbeddingProvider
    from techai_webutils.core.interfaces.routing import RouteClassifier
    from techai_webutils.core.types.routing import Route


class RouteClassifierKind(StrEnum):
    """The route classifier backends."""

    STUB = "stub"
    """Each step's own route (the default; reproduces per-step model choice)."""
    EMBEDDING = "embedding"
    """The route whose exemplars the query is most similar to."""
    DISTILLED = "distilled"
    """A trained head over the request's query embedding (the student)."""
    LLM = "llm"
    """One LLM call over the versioned teacher prompt (the teacher)."""
    TIERED = "tiered"
    """The student inline, the teacher in the background on the doubtful requests."""


_LEARNED_KINDS = frozenset({
    RouteClassifierKind.DISTILLED,
    RouteClassifierKind.LLM,
    RouteClassifierKind.TIERED,
})
"""The kinds ``classifier.learned`` builds."""


class RouteClassifierOptions(TypedDict, total=False):
    """The collaborators a classifier kind may need (all optional, by keyword)."""

    routes: Mapping[str, Route] | None
    """The parsed routes (``embedding``: their exemplars and thresholds)."""
    embedding: EmbeddingProvider | None
    """The embedder (``embedding``; pass the per-request memo). With one, the learned
    kinds use ``embedding`` as their cold-start inline classifier."""
    learning: RouteLearningDependencies | None
    """The registry, teacher, hint cache, sample sink and metrics the learned kinds
    (``distilled``, ``llm``, ``tiered``) are built over."""


def route_classifier_from_config(
    raw: Mapping[str, object],
    *,
    route_names: frozenset[str],
    default_route: str,
    **options: Unpack[RouteClassifierOptions],
) -> RouteClassifier:
    """Build the classifier ``raw["kind"]`` selects (``stub`` by default).

    Args:
        raw: The classifier config (``kind``; ``top_k`` for ``embedding``; the learned
            kinds' blocks, ``classifier.learned``).
        route_names: The configured routes' names.
        default_route: The route a step with no route of its own uses.
        **options: ``routes``, ``embedding`` and ``learning``, as each kind needs.

    Returns:
        The classifier ``raw["kind"]`` selects (``stub`` by default), wrapped in a
        ``StepBoundClassifier`` when a given route is ``step_bound``.

    A callee raises ``AppValueError`` (``INVALID_INPUT``) for an unknown kind and
    ``AppError`` (``INVALID_INPUT``) for ``embedding`` without routes or an embedder, or
    a learned kind without the collaborators it needs.

    """
    classifier = _kind_classifier(
        raw, route_names=route_names, default_route=default_route, **options
    )
    routes = options.get("routes") or {}
    bound = frozenset(name for name, route in routes.items() if route.step_bound)
    return StepBoundClassifier(classifier, bound) if bound else classifier


def _kind_classifier(
    raw: Mapping[str, object],
    *,
    route_names: frozenset[str],
    default_route: str,
    **options: Unpack[RouteClassifierOptions],
) -> RouteClassifier:
    """Build the classifier of the kind ``raw["kind"]`` selects, unwrapped.

    Args:
        raw: The classifier config.
        route_names: The configured routes' names.
        default_route: The route a step with no route of its own uses.
        **options: ``routes``, ``embedding`` and ``learning``, as each kind needs.

    Returns:
        The classifier of that kind.

    Raises:
        AppValueError: ``INVALID_INPUT`` for an unknown kind.
        AppError: ``INVALID_INPUT`` for ``embedding`` without routes or an embedder, or
            a learned kind without the collaborators it needs.

    """
    kind = str(raw.get("kind", RouteClassifierKind.STUB))
    stub = StubRouteClassifier(route_names, default_route)
    routes, embedding = options.get("routes"), options.get("embedding")
    if kind == RouteClassifierKind.STUB:
        return stub
    if kind == RouteClassifierKind.EMBEDDING:
        if routes is None or embedding is None:
            msg = "embedding route classifier requires routes and an embedder"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        return _embedding_classifier(raw, routes, embedding, stub)
    if kind in _LEARNED_KINDS:
        catalog = routes or {}
        inline: RouteClassifier = stub
        if embedding is not None and any(r.exemplars for r in catalog.values()):
            inline = _embedding_classifier(raw, catalog, embedding, stub)
        module = importlib.import_module(
            "techai_webutils.clients.model_gateway.routed.classifier.learned"
        )
        base = cast("type[LearnedBase]", module.LearnedBase)
        build = cast(
            "Callable[[str, Mapping[str, object], LearnedBase], RouteClassifier]",
            module.learned_classifier_from_config,
        )
        learning = options.get("learning")
        return build(
            kind, raw, base(stub=stub, inline=inline, routes=catalog, learning=learning)
        )
    msg = f"unknown route classifier kind: {kind!r}"
    raise AppValueError(msg)


def _embedding_classifier(
    raw: Mapping[str, object],
    routes: Mapping[str, Route],
    embedding: EmbeddingProvider,
    stub: StubRouteClassifier,
) -> RouteClassifier:
    """Build the exemplar-similarity classifier (imported lazily).

    Args:
        raw: The classifier block (``top_k``).
        routes: The routes and their exemplars.
        embedding: The embedder.
        stub: The step fallback.

    Returns:
        The embedding classifier.

    """
    embedding_route_classifier_cls = cast(
        "type[_LazyEmbeddingRouteClassifier]",
        importlib.import_module(
            "techai_webutils.clients.model_gateway.routed.classifier.embedding"
        ).EmbeddingRouteClassifier,
    )
    return embedding_route_classifier_cls(
        routes, embedding, stub, top_k=int(cast("int", raw.get("top_k", 3)))
    )
