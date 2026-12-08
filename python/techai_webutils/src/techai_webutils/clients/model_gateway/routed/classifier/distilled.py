"""The ``distilled`` route classifier: a trained head over the request's query embedding.

The student. The head's architecture (an optional ReLU hidden layer, then a class head, a
complexity head and a needs head) is the artifact's, loaded from a
``RouterArtifactSource`` by version: the configured ``live`` version plans, and the
registry's ``shadow`` alias, when it holds an artifact, classifies the same embedding for
the record only. Inference is a few small matrix products, with no network call.

The classifier never answers from a vector it was not trained for: with no live
artifact, no embedding on the request, or an embedding from another model (counted
``distilled_embedding_mismatch``), the fallback classifier (``embedding``) answers. A
failed reload keeps the last good artifact (counted ``distilled_artifact_load_failed``).
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, cast, final

import numpy as np

from techai_webutils.core.types.route_classifier import (
    COMPLEXITY_LEVELS,
    NEEDS,
    ComplexityLevel,
    ShadowClassification,
)
from techai_webutils.core.types.routing import Classification, PlanRequirements
from techai_webutils.foundation.logger import get_logger

if TYPE_CHECKING:
    from numpy.typing import NDArray

    from techai_webutils.core.interfaces.metrics import MetricCounter
    from techai_webutils.core.interfaces.model_gateway import RouteContext
    from techai_webutils.core.interfaces.routing import (
        RouteClassifier,
        RouterArtifactSource,
    )
    from techai_webutils.core.types.route_classifier import (
        DenseLayer,
        QueryEmbedding,
        RouterArtifact,
    )

logger = get_logger(__name__)

SHADOW_ALIAS = "shadow"
"""The registry alias naming the candidate artifact the trainer last promoted."""

CLASSIFIER_EVENTS_METRIC = "routed_classifier_events_total"
"""The counter of classifier events by ``event`` (``distilled_embedding_mismatch``,
``distilled_artifact_load_failed``, ``llm_classifier_parse_failed``, …)."""

_KIND = "distilled"
"""The name this classifier reports as ``Classification.classifier``."""

_NEED_THRESHOLD = 0.5
"""A need is predicted when its sigmoid reaches this probability."""


@dataclass(frozen=True, slots=True)
class _Dense:
    """A dense layer as arrays, ready to apply."""

    weights: NDArray[np.float64]
    """``(outputs, inputs)``."""
    bias: NDArray[np.float64]
    """``(outputs,)``."""

    @classmethod
    def of(cls, layer: DenseLayer) -> _Dense:
        """Convert an artifact layer into arrays.

        Args:
            layer: The artifact's layer.

        Returns:
            The layer as arrays.

        """
        return cls(
            weights=np.asarray(layer.weights, dtype=np.float64).reshape(
                layer.outputs, layer.inputs
            ),
            bias=np.asarray(layer.bias, dtype=np.float64),
        )

    def __call__(self, x: NDArray[np.float64]) -> NDArray[np.float64]:
        """Apply the layer.

        Args:
            x: The input vector.

        Returns:
            ``weights @ x + bias``.

        """
        return self.weights @ x + self.bias


@dataclass(frozen=True, slots=True)
class _Head:
    """A loaded artifact, converted once, so each request only multiplies."""

    artifact: RouterArtifact
    """The artifact the arrays came from."""
    hidden: _Dense | None
    """The optional ReLU layer."""
    classes: _Dense
    """The class head."""
    complexity: _Dense | None
    """The complexity head."""
    needs: _Dense | None
    """The needs head."""

    @classmethod
    def of(cls, artifact: RouterArtifact) -> _Head:
        """Convert ``artifact`` into arrays.

        Args:
            artifact: The loaded artifact.

        Returns:
            The head.

        """
        return cls(
            artifact=artifact,
            hidden=_Dense.of(artifact.hidden) if artifact.hidden else None,
            classes=_Dense.of(artifact.class_head),
            complexity=(
                _Dense.of(artifact.complexity_head) if artifact.complexity_head else None
            ),
            needs=_Dense.of(artifact.needs_head) if artifact.needs_head else None,
        )

    def accepts(self, embedding: QueryEmbedding) -> bool:
        """Return whether ``embedding`` comes from the head's model and has its width.

        Args:
            embedding: The request's embedding.

        Returns:
            Whether the head may classify it.

        """
        first = self.artifact.hidden or self.artifact.class_head
        return (
            embedding.model_id == self.artifact.embedding_model_id
            and len(embedding.vector) == first.inputs
        )

    def classify(self, vector: tuple[float, ...]) -> Classification:
        """Classify ``vector`` (whose model and width :meth:`accepts` checked).

        Args:
            vector: The query embedding.

        Returns:
            The class, its confidence and margin, the complexity and the needs.

        """
        x = np.asarray(vector, dtype=np.float64)
        features = np.maximum(self.hidden(x), 0.0) if self.hidden else x
        probs = _softmax(self.classes(features))
        best = int(np.argmax(probs))
        ranked = sorted(cast("list[float]", probs.tolist()), reverse=True)
        top = ranked[0]
        runner_up = ranked[1] if len(ranked) > 1 else 0.0
        complexity = ComplexityLevel.MEDIUM
        if self.complexity is not None:
            complexity = COMPLEXITY_LEVELS[int(np.argmax(self.complexity(features)))]
        needs: dict[str, bool] = dict.fromkeys(NEEDS, False)
        if self.needs is not None:
            logits = self.needs(features)
            chances = cast("list[float]", (1.0 / (1.0 + np.exp(-logits))).tolist())
            needs = {
                need: chance >= _NEED_THRESHOLD
                for need, chance in zip(NEEDS, chances, strict=True)
            }
        return Classification(
            route=self.artifact.classes[best],
            confidence=top,
            margin=top - runner_up,
            complexity=complexity,
            requirements=PlanRequirements(**needs),
            classifier=_KIND,
            version=self.artifact.version,
        )


def _softmax(logits: NDArray[np.float64]) -> NDArray[np.float64]:
    """Return the softmax of ``logits`` (shifted by the max, so it cannot overflow).

    Args:
        logits: The class logits.

    Returns:
        Probabilities summing to 1.

    """
    shifted = np.exp(logits - np.max(logits))
    return cast("NDArray[np.float64]", shifted / shifted.sum())


@final
class DistilledRouteClassifier:
    """Classifies the request's query embedding with the live trained head."""

    def __init__(
        self,
        source: RouterArtifactSource,
        fallback: RouteClassifier,
        *,
        live_version: str,
        refresh_s: float = 300.0,
        events: MetricCounter | None = None,
    ) -> None:
        """Bind the registry, the fallback and the live version.

        Args:
            source: Loads artifacts by version (and the ``shadow`` alias).
            fallback: Answers when the head cannot (the ``embedding`` classifier).
            live_version: The version that plans; empty: no live artifact.
            refresh_s: Seconds between registry polls after ``warm``; 0 never polls.
            events: ``routed_classifier_events_total``; ``None`` counts nothing.

        """
        self._source = source
        self._fallback = fallback
        self._live_version = live_version
        self._events = events
        self._live: _Head | None = None
        self._shadow: _Head | None = None
        self._refresh_s = refresh_s
        self._poller: asyncio.Task[None] | None = None

    @property
    def available(self) -> bool:
        """Whether a live artifact is loaded (the tiered classifier's cold-start test)."""
        return self._live is not None

    def accepts(self, embedding: QueryEmbedding | None) -> bool:
        """Return whether the live head would classify ``embedding`` itself.

        Args:
            embedding: The request's embedding, if any.

        Returns:
            ``True`` when a live head is loaded and ``embedding`` is from its model.

        """
        return (
            self._live is not None
            and embedding is not None
            and self._live.accepts(embedding)
        )

    async def refresh(self) -> None:
        """Reload the live version and the shadow alias; keep the last good on failure.

        Both are re-read on every refresh (either may be a registry alias that moved). A
        load that raises, or a live version the registry does not hold, keeps the
        artifact already loaded and counts ``distilled_artifact_load_failed``; a shadow
        alias that holds nothing clears the shadow (there is no candidate).
        """
        if self._live_version:
            live = await self._load(self._live_version)
            if live is None:
                self._count("distilled_artifact_load_failed")
            elif self._live is None or self._live.artifact.version != live.version:
                self._live = _Head.of(live)
        try:
            shadow = await self._source.load(SHADOW_ALIAS)
        except Exception:
            logger.exception("shadow router artifact load failed")
            self._count("distilled_artifact_load_failed")
            return
        if shadow is None:
            self._shadow = None
        elif self._shadow is None or self._shadow.artifact.version != shadow.version:
            self._shadow = _Head.of(shadow)

    async def warm(self) -> None:
        """Load the artifacts once, then poll the registry every ``refresh_s`` seconds.

        A registry outage at start-up is not fatal: the classifier starts cold and the
        fallback answers until a poll loads the live artifact.
        """
        await self.refresh()
        if self._refresh_s > 0 and self._poller is None:
            self._poller = asyncio.create_task(self._poll())

    async def aclose(self) -> None:
        """Stop polling the registry."""
        if self._poller is None:
            return
        _ = self._poller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._poller
        self._poller = None

    async def _poll(self) -> None:
        """Refresh every ``refresh_s`` seconds until cancelled (aliases move)."""
        while True:
            await asyncio.sleep(self._refresh_s)
            await self.refresh()

    async def classify(
        self,
        ctx: RouteContext,
        query: str,
        *,
        embedding: QueryEmbedding | None = None,
    ) -> Classification:
        """Classify ``embedding`` with the live head, else let the fallback answer.

        Args:
            ctx: The request's routing context.
            query: The query (only the fallback reads it).
            embedding: The query embedding the caller computed.

        Returns:
            The live head's classification with the shadow head's verdict attached, or
            the fallback's when no live head may classify ``embedding``.

        """
        live = self._live
        if live is None or embedding is None:
            return await self._fallback.classify(ctx, query, embedding=embedding)
        if not live.accepts(embedding):
            self._count("distilled_embedding_mismatch")
            return await self._fallback.classify(ctx, query, embedding=embedding)
        verdict = live.classify(embedding.vector)
        shadow = self._shadow
        if shadow is None or not shadow.accepts(embedding):
            return verdict
        theirs = shadow.classify(embedding.vector)
        return replace(
            verdict,
            shadow=ShadowClassification(
                route=theirs.route,
                confidence=theirs.confidence,
                artifact_version=shadow.artifact.version,
            ),
        )

    async def _load(self, version: str) -> RouterArtifact | None:
        """Load ``version``; ``None`` (logged) when the registry fails or lacks it.

        Args:
            version: The version to load.

        Returns:
            The artifact, or ``None``.

        """
        try:
            return await self._source.load(version)
        except Exception:
            logger.exception("router artifact load failed", extra={"version": version})
            return None

    def _count(self, event: str) -> None:
        """Count ``event`` when a counter is bound.

        Args:
            event: The event label.

        """
        if self._events is not None:
            self._events.increment(event=event)
