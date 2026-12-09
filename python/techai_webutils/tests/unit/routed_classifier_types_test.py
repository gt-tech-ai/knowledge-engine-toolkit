"""Unit tests for the learned route classifiers' value types and the extended needs."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

import pytest

from techai_webutils.clients.model_gateway.routed.learning import (
    router_artifact_source_from_config,
    routing_sample_sink_from_config,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.types.route_classifier import (
    DenseLayer,
    QueryEmbedding,
    RouterArtifact,
    RoutingSample,
)
from techai_webutils.core.types.routing import (
    Capabilities,
    CatalogEndpointRef,
    Classification,
    RouteRequirements,
    requirements_hash,
)

if TYPE_CHECKING:
    from collections.abc import Callable

_SCORED_QUALITY = 0.9
_PRIOR_QUALITY = 0.5


def _layer(outputs: int, inputs: int) -> DenseLayer:
    """Return a zero dense layer of the given shape.

    Args:
        outputs: Rows.
        inputs: Columns.

    Returns:
        The layer.

    """
    return DenseLayer(
        weights=tuple(tuple(0.0 for _ in range(inputs)) for _ in range(outputs)),
        bias=tuple(0.0 for _ in range(outputs)),
    )


def test_requirements_hash_keeps_legacy_keys_and_splits_on_new_needs() -> None:
    """Test that the sticky key is stable for old calls and distinct per new need.

    **Why this test is important:**
      - A changed hash for a call with no new need would drop every cached
        conversation plan on deploy; a need left out of the hash would serve a cached
        plan whose model cannot meet it.

    **What it tests:**
      - a call with no new need hashes exactly as before (streaming and tools only)
      - each new need gives its own, different key
    """
    legacy = hashlib.sha256(
        json.dumps(
            {"streaming": True, "tools": False}, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    needs = [
        RouteRequirements(streaming=True, json=True),
        RouteRequirements(streaming=True, vision=True),
        RouteRequirements(streaming=True, long_context=True),
        RouteRequirements(streaming=True, reasoning=True),
    ]

    assert requirements_hash(RouteRequirements(streaming=True)) == legacy
    assert len({legacy, *(requirements_hash(n) for n in needs)}) == len(needs) + 1


def test_router_artifact_rejects_heads_that_do_not_fit() -> None:
    """Test that a malformed artifact is refused when it is built.

    **Why this test is important:**
      - A head whose shape does not match would fail (or silently misclassify) on
        every request after a reload; refusing it at load keeps the last good one.

    **What it tests:**
      - a ragged layer, a class head of the wrong width and a needs head of the wrong
        size each raise ``INVALID_INPUT``; a well-formed artifact builds
    """
    with pytest.raises(AppError) as ragged:
        _ = DenseLayer(weights=((1.0, 2.0), (1.0,)), bias=(0.0, 0.0))
    bad: list[Callable[[], RouterArtifact]] = [
        lambda: RouterArtifact("v1", "m", ("a", "b", "c"), _layer(2, 4)),
        lambda: RouterArtifact(
            "v1", "m", ("a", "b"), _layer(2, 4), needs_head=_layer(4, 4)
        ),
        lambda: RouterArtifact(
            "v1",
            "m",
            ("a", "b"),
            _layer(2, 3),
            hidden=_layer(3, 4),
            complexity_head=_layer(3, 4),
        ),
    ]
    codes: list[ErrorCode] = []
    for build in bad:
        with pytest.raises(AppError) as err:
            _ = build()
        codes.append(err.value.code)

    good = RouterArtifact(
        version="v1",
        embedding_model_id="m",
        classes=("a", "b"),
        hidden=_layer(3, 4),
        class_head=_layer(2, 3),
        complexity_head=_layer(3, 3),
        needs_head=_layer(5, 3),
    )
    assert ragged.value.code == ErrorCode.INVALID_INPUT
    assert codes == [ErrorCode.INVALID_INPUT] * len(bad)
    assert good.classes == ("a", "b")


def test_catalog_quality_for_prefers_the_class_score() -> None:
    """Test that a measured per-class score beats the model's flat prior.

    **Why this test is important:**
      - The ranker's quality floor is per task class; a flat prior would keep a model
        that is weak on that class or drop one that is strong on it.

    **What it tests:**
      - a scored class returns its score; an unscored class returns the prior
    """
    ref = CatalogEndpointRef(
        model_id="p/m",
        endpoint="e",
        capabilities=Capabilities(context_tokens=1, max_output=1),
        quality=_PRIOR_QUALITY,
        ttft_ms=1,
        region="r",
        zero_retention=True,
        scores={"summarize": _SCORED_QUALITY},
    )

    assert ref.quality_for("summarize") == _SCORED_QUALITY
    assert ref.quality_for("lookup") == _PRIOR_QUALITY


def test_classification_equality_ignores_the_reporting_name() -> None:
    """Test that which classifier answered is not part of the answer.

    **Why this test is important:**
      - The tiered composition compares answers across backends; the backend's name
        is reporting metadata and must not make equal answers differ.

    **What it tests:**
      - two classifications differing only in ``classifier`` are equal; differing in
        ``margin`` they are not
    """
    a = Classification(route="r", confidence=0.5, classifier="distilled")

    assert a == Classification(route="r", confidence=0.5, classifier="embedding")
    assert a != Classification(route="r", confidence=0.5, margin=0.1)


@pytest.mark.asyncio
async def test_learning_ports_default_to_no_artifact_and_a_dropping_sink() -> None:
    """Test that the learning ports boot with zero infrastructure and reject typos.

    **Why this test is important:**
      - A gateway configured without a registry must still route (the distilled
        classifier falls back); a misspelt kind must fail the boot, not silently drop
        every label.

    **What it tests:**
      - the default source loads no artifact and the default sink accepts a sample
      - an unknown kind raises ``INVALID_INPUT`` for each port
    """
    source = router_artifact_source_from_config({})
    sink = routing_sample_sink_from_config({})
    sample = RoutingSample(
        org_id="o",
        embedding=QueryEmbedding(vector=(1.0,), model_id="m"),
        task_class="lookup",
        confidence=0.9,
        prompt_version="teacher_v1",
        trigger="audit",
    )

    loaded = await source.load("live")
    await sink.publish(sample)
    with pytest.raises(AppError) as bad_source:
        _ = router_artifact_source_from_config({"kind": "s3"})
    with pytest.raises(AppError) as bad_sink:
        _ = routing_sample_sink_from_config({"kind": "kafka"})

    assert loaded is None
    assert (bad_source.value.code, bad_sink.value.code) == (
        ErrorCode.INVALID_INPUT,
        ErrorCode.INVALID_INPUT,
    )
