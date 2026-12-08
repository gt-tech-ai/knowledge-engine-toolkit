"""Unit tests for the ``distilled`` route classifier over hand-built router artifacts.

The artifact source is the one external boundary (the router artifact registry), so it
is a ``MagicMock``; the fallback classifier is the shipped ``stub`` kind.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest

from techai_webutils.clients.model_gateway.routed.classifier.distilled import (
    SHADOW_ALIAS,
    DistilledRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.stub import (
    StubRouteClassifier,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.metrics import MetricCounter
from techai_webutils.core.interfaces.model_gateway import RouteContext
from techai_webutils.core.types.route_classifier import (
    ComplexityLevel,
    DenseLayer,
    QueryEmbedding,
    RouterArtifact,
)
from techai_webutils.core.types.routing import PlanRequirements

if TYPE_CHECKING:
    from collections.abc import Mapping

_CTX = RouteContext(step="generate", tenant_id="org-1")
_MODEL = "titan-v2"
_LOOKUP = QueryEmbedding(vector=(1.0, 0.0), model_id=_MODEL)
_P99_BUDGET_S = 0.005
_RUNS = 500


def _artifact(version: str, *, swap: bool = False) -> RouterArtifact:
    """Return a two-class head: the first axis means ``lookup``, the second ``summarize``.

    The complexity head says ``high`` for the second axis; the needs head turns on
    ``json`` for the first axis. ``swap`` reverses the classes (a disagreeing shadow).

    Args:
        version: The artifact's version.
        swap: Whether to reverse the class order.

    Returns:
        The artifact.

    """
    classes = ("summarize", "lookup") if swap else ("lookup", "summarize")
    return RouterArtifact(
        version=version,
        embedding_model_id=_MODEL,
        classes=classes,
        class_head=DenseLayer(weights=((4.0, 0.0), (0.0, 4.0)), bias=(0.0, 0.0)),
        complexity_head=DenseLayer(
            weights=((0.0, 0.0), (1.0, 0.0), (0.0, 5.0)), bias=(0.0, 0.0, 0.0)
        ),
        needs_head=DenseLayer(
            weights=((0.0, 0.0), (9.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0)),
            bias=(-1.0, -1.0, -1.0, -1.0, -1.0),
        ),
    )


def _source(artifacts: Mapping[str, RouterArtifact | Exception | None]) -> MagicMock:
    """Return a mocked artifact registry answering ``artifacts`` by version.

    Args:
        artifacts: Version (or alias) → the artifact, an error to raise, or ``None``.

    Returns:
        The mocked source.

    """

    def load(version: str) -> RouterArtifact | None:
        found = artifacts.get(version)
        if isinstance(found, Exception):
            raise found
        return found

    source = MagicMock()
    source.load = AsyncMock(side_effect=load)
    return source


def _classifier(
    artifacts: Mapping[str, RouterArtifact | Exception | None],
    events: MetricCounter | None = None,
) -> DistilledRouteClassifier:
    """Return a distilled classifier over ``artifacts`` with live version ``v1``.

    Args:
        artifacts: What the registry holds.
        events: The event counter, if the test reads it.

    Returns:
        The classifier.

    """
    return DistilledRouteClassifier(
        _source(artifacts),
        StubRouteClassifier(frozenset({"generate"}), "generate"),
        live_version="v1",
        events=events,
    )


@pytest.mark.asyncio
async def test_distilled_classifies_from_request_embedding() -> None:
    """Test that the live head classifies the request's own embedding.

    **Why this test is important:**
      - The student is the inline classifier; it must answer from the embedding the
        caller already computed, with the class, complexity and needs its heads predict.

    **What it tests:**
      - the first axis classifies as ``lookup`` with confidence ≈ 0.98, a margin, the
        ``json`` need and the default complexity
      - the second axis classifies as ``summarize`` with ``high`` complexity, no needs
    """
    classifier = _classifier({"v1": _artifact("v1")})
    await classifier.refresh()

    lookup = await classifier.classify(_CTX, "q", embedding=_LOOKUP)
    summarize = await classifier.classify(
        _CTX, "q", embedding=QueryEmbedding(vector=(0.0, 1.0), model_id=_MODEL)
    )

    assert (lookup.route, round(lookup.confidence, 2), lookup.classifier) == (
        "lookup",
        0.98,
        "distilled",
    )
    assert lookup.margin == pytest.approx(lookup.confidence - (1 - lookup.confidence))
    assert lookup.requirements == PlanRequirements(json=True)
    assert lookup.complexity == ComplexityLevel.MEDIUM
    assert (summarize.route, summarize.complexity, summarize.requirements) == (
        "summarize",
        ComplexityLevel.HIGH,
        PlanRequirements(),
    )
    assert classifier.available


@pytest.mark.asyncio
async def test_distilled_falls_back_without_artifact_or_on_model_mismatch() -> None:
    """Test that a head is never applied to a vector it was not trained for.

    **Why this test is important:**
      - Vectors from another embedding model live in another space; classifying them
        would route confidently and wrongly. Cold start must still route.

    **What it tests:**
      - with no live artifact the fallback's route answers and nothing is counted
      - a vector from another model goes to the fallback and counts
        ``distilled_embedding_mismatch``
    """
    events = MagicMock(spec=MetricCounter)
    increment = MagicMock()
    events.increment = increment
    cold = _classifier({}, events)
    warm = _classifier({"v1": _artifact("v1")}, events)
    await cold.refresh()
    await warm.refresh()
    increment.reset_mock()

    no_artifact = await cold.classify(_CTX, "q", embedding=_LOOKUP)
    other = await warm.classify(
        _CTX, "q", embedding=QueryEmbedding(vector=(1.0, 0.0), model_id="cohere-v3")
    )

    assert (no_artifact.route, no_artifact.classifier) == ("generate", "stub")
    assert (other.route, other.classifier) == ("generate", "stub")
    increment.assert_called_once_with(event="distilled_embedding_mismatch")
    assert not cold.available


@pytest.mark.asyncio
async def test_distilled_attaches_the_shadow_verdict() -> None:
    """Test that the shadow artifact's verdict rides along and is never acted on.

    **Why this test is important:**
      - A candidate head is promoted on its agreement with the live one; the record
        needs its verdict on real traffic, but it must not change the route.

    **What it tests:**
      - with a disagreeing shadow loaded, the route stays the live head's ``lookup``
        and the shadow verdict says ``summarize`` from version ``v2``
    """
    classifier = _classifier({
        "v1": _artifact("v1"),
        SHADOW_ALIAS: _artifact("v2", swap=True),
    })
    await classifier.refresh()

    verdict = await classifier.classify(_CTX, "q", embedding=_LOOKUP)

    assert verdict.route == "lookup"
    assert verdict.shadow is not None
    assert (verdict.shadow.route, verdict.shadow.artifact_version) == ("summarize", "v2")


@pytest.mark.asyncio
async def test_distilled_keeps_the_last_good_artifact_when_a_reload_fails() -> None:
    """Test that a registry outage never unloads a working head.

    **Why this test is important:**
      - The registry is polled; a transient failure must not turn the student off and
        push every request to the slower fallback.

    **What it tests:**
      - after ``v1`` loads, a refresh while the registry raises keeps ``v1``
        classifying and counts ``distilled_artifact_load_failed``
    """
    events = MagicMock(spec=MetricCounter)
    increment = MagicMock()
    events.increment = increment
    artifacts: dict[str, RouterArtifact | Exception | None] = {"v1": _artifact("v1")}
    classifier = _classifier(artifacts, events)
    await classifier.refresh()
    outage = AppError(ErrorCode.UNAVAILABLE, "registry down")
    artifacts.update({"v1": outage, SHADOW_ALIAS: outage})

    await classifier.refresh()
    verdict = await classifier.classify(_CTX, "q", embedding=_LOOKUP)

    assert (verdict.route, verdict.classifier) == ("lookup", "distilled")
    increment.assert_called_with(event="distilled_artifact_load_failed")


@pytest.mark.slow
@pytest.mark.asyncio
async def test_distilled_inference_p99_is_under_five_milliseconds() -> None:
    """Test the student's inline latency budget.

    **Why this test is important:**
      - The distilled head runs inside ``Route`` on every request; the story sets a
        single-digit-millisecond p99 budget.

    **What it tests:**
      - over 500 classifications of a 1024-wide embedding through a 256-unit hidden
        layer, the 99th-percentile time is under 5 ms
    """
    width, hidden, classes = 1024, 256, 12
    artifact = RouterArtifact(
        version="v1",
        embedding_model_id=_MODEL,
        classes=tuple(f"c{i}" for i in range(classes)),
        hidden=DenseLayer(
            weights=tuple(
                tuple(0.001 * ((i + j) % 7) for j in range(width)) for i in range(hidden)
            ),
            bias=(0.0,) * hidden,
        ),
        class_head=DenseLayer(
            weights=tuple(
                tuple(0.01 * ((i * j) % 5) for j in range(hidden)) for i in range(classes)
            ),
            bias=(0.0,) * classes,
        ),
    )
    classifier = _classifier({"v1": artifact})
    await classifier.refresh()
    embedding = QueryEmbedding(vector=tuple(0.5 for _ in range(width)), model_id=_MODEL)

    timings: list[float] = []
    for _ in range(_RUNS):
        start = time.perf_counter()
        _ = await classifier.classify(_CTX, "q", embedding=embedding)
        timings.append(time.perf_counter() - start)
    timings.sort()

    assert timings[int(_RUNS * 0.99) - 1] < _P99_BUDGET_S
