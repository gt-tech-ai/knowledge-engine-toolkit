"""Unit tests for the hard needs, per-class catalog scores and the plan's reasoning level.

The catalog is parsed from config (the real parser); the planner composes the real
``distilled`` classifier over a mocked artifact registry, the one external boundary.
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from techai_webutils.clients.model_gateway.routed.catalog import (
    ModelCatalog,
    parse_routes,
)
from techai_webutils.clients.model_gateway.routed.classifier.distilled import (
    DistilledRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.stub import (
    StubRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.filter import filter_candidates
from techai_webutils.clients.model_gateway.routed.planner.local import LocalPlanner
from techai_webutils.clients.model_gateway.routed.ranker import (
    candidate_ranker_from_config,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.model_gateway import RouteContext
from techai_webutils.core.types.route_classifier import (
    DenseLayer,
    QueryEmbedding,
    RouterArtifact,
)
from techai_webutils.core.types.routing import (
    PlanInput,
    PlanRequirements,
    ReasoningLevel,
    RouteRequirements,
    RoutingPolicy,
)
from techai_webutils.foundation.tokens.cost import ModelPrice, PriceTable

_MODEL = "titan-v2"
_CTX = RouteContext(tenant_id="org-1", step="extraction")
_PRICE = ModelPrice(Decimal("0.001"), Decimal("0.001"), Decimal(0))
_EMBEDDING = QueryEmbedding(vector=(1.0,), model_id=_MODEL)
_JSON = (-5.0, 5.0, -5.0, -5.0, -5.0)
"""Needs-head biases predicting JSON only (``NEEDS`` order)."""
_VISION = (-5.0, -5.0, 5.0, -5.0, -5.0)
"""Needs-head biases predicting vision only."""


def _model(quality: float, **capabilities: bool) -> dict[str, object]:
    """Return one catalog model with a 100k window and the given flags.

    Args:
        quality: Its flat quality prior.
        **capabilities: Capability flags (``tools``, ``json``, ``vision``).

    Returns:
        The model's catalog entry.

    """
    return {
        "capabilities": {"context_tokens": 100_000, "max_output": 4096, **capabilities},
        "quality": quality,
        "ttft_ms": 500,
        "endpoints": [{"name": "e", "llm": {"kind": "stub", "model": "m"}}],
    }


def _catalog(**extra: dict[str, object]) -> ModelCatalog:
    """Return a catalog: ``plain/m``, ``tools/m``, ``json/m``, ``vision/m``, ``extra``.

    Args:
        **extra: More models by id (``__`` in a key stands for ``/``).

    Returns:
        The catalog.

    """
    raw: dict[str, object] = {
        "plain/m": _model(0.5),
        "tools/m": _model(0.5, tools=True),
        "json/m": _model(0.5, json=True),
        "vision/m": _model(0.5, vision=True),
    }
    raw.update({key.replace("__", "/"): value for key, value in extra.items()})
    return ModelCatalog.from_mapping(raw, priced_ids=None)


async def _student(needs: tuple[float, ...]) -> DistilledRouteClassifier:
    """Return a loaded one-class student: ``extraction``, high complexity, ``needs``.

    Args:
        needs: The needs head's biases (a positive bias predicts the need).

    Returns:
        The warmed classifier.

    """
    artifact = RouterArtifact(
        version="v1",
        embedding_model_id=_MODEL,
        classes=("extraction",),
        class_head=DenseLayer(weights=((1.0,),), bias=(0.0,)),
        complexity_head=DenseLayer(weights=((0.0,),) * 3, bias=(0.0, 0.0, 5.0)),
        needs_head=DenseLayer(weights=((0.0,),) * 5, bias=needs),
    )
    source = MagicMock()
    source.load = AsyncMock(side_effect=lambda v: artifact if v == "v1" else None)
    student = DistilledRouteClassifier(
        source,
        StubRouteClassifier(frozenset({"extraction"}), "extraction"),
        live_version="v1",
        refresh_s=0,
    )
    await student.refresh()
    return student


@pytest.mark.parametrize(
    ("needs", "kept"),
    [
        (RouteRequirements(tools=True), ["tools/m@e"]),
        (RouteRequirements(json=True), ["json/m@e"]),
        (RouteRequirements(vision=True), ["vision/m@e"]),
    ],
    ids=["tools", "json", "vision"],
)
def test_filter_drops_candidates_that_cannot_meet_a_hard_need(
    needs: RouteRequirements, kept: list[str]
) -> None:
    """Test that each hard need drops the models without it, for ``capability``.

    **Why this test is important:**
      - A JSON-mode call sent to a model with no JSON mode, or an image to a text-only
        model, fails at the provider after the user has waited.

    **What it tests:**
      - for each of tools, JSON and vision, only the capable model survives and every
        other is rejected as ``capability``

    Args:
        needs: The call's hard needs.
        kept: The candidates expected to survive the filter.

    """
    result = filter_candidates(_catalog().refs, RoutingPolicy(), _CTX, needs)

    assert [ref.key for ref in result.kept] == kept
    assert set(result.rejections.values()) == {"capability"}


@pytest.mark.asyncio
async def test_planner_applies_predicted_needs_and_sets_the_reasoning_level() -> None:
    """Test that the student's predictions shape the plan.

    **Why this test is important:**
      - The request shape cannot show that a question wants a table back or a careful
        derivation; the classifier's predictions are the only signal, and the plan
        must act on them.

    **What it tests:**
      - a predicted JSON need narrows the candidates to ``json/m`` (the rest rejected
        as ``capability``) and a predicted high complexity sets ``high`` reasoning
      - a predicted vision need that no candidate meets drops nothing
    """
    catalog = _catalog()
    routes = parse_routes({"extraction": {"default_model": "plain/m"}}, catalog)
    ranker = candidate_ranker_from_config({})
    no_vision = tuple(r for r in catalog.refs if r.model_id != "vision/m")

    plan = await LocalPlanner(await _student(_JSON), ranker, routes).plan(
        _CTX, PlanInput(query="q", candidates=catalog.refs, embedding=_EMBEDDING)
    )
    unmet = await LocalPlanner(await _student(_VISION), ranker, routes).plan(
        _CTX, PlanInput(query="q", candidates=no_vision, embedding=_EMBEDDING)
    )

    assert [ref.key for ref in plan.ordered] == ["json/m@e"]
    assert plan.rejections["plain/m@e"] == "capability"
    assert (plan.reasoning_level, plan.requirements) == (
        ReasoningLevel.HIGH,
        PlanRequirements(json=True),
    )
    assert len(unmet.ordered) == len(no_vision)
    assert "capability" not in unmet.rejections.values()


@pytest.mark.asyncio
async def test_catalog_scores_rank_by_task_class_and_fail_loudly() -> None:
    """Test per-class scores from parse to rank.

    **Why this test is important:**
      - A cheap model that is good at extraction should win extraction; a score out of
        range, or a scored model with no score for a class it serves, is a config
        error that must stop the boot.

    **What it tests:**
      - ``cheap/m`` (prior 0.6, extraction 0.95) ranks ahead of ``strong/m`` (prior
        0.9, extraction 0.5) under the ``quality`` objective
      - a score of 1.5, and a route naming a scored model without its class, each
        raise ``INVALID_INPUT``
    """
    catalog = _catalog(
        strong__m={**_model(0.9), "scores": {"extraction": 0.5}},
        cheap__m={**_model(0.6), "scores": {"extraction": 0.95}},
    )
    routes = parse_routes(
        {"extraction": {"default_model": "strong/m", "preferred": ["cheap/m"]}}, catalog
    )
    ranker = candidate_ranker_from_config(
        {"kind": "cost_aware"},
        prices=PriceTable(
            prices=dict.fromkeys(catalog.model_ids, _PRICE), version="test"
        ),
    )
    scored = [r for r in catalog.refs if r.scores]

    with pytest.raises(AppError) as out_of_range:
        _ = _catalog(bad__m={**_model(0.5), "scores": {"extraction": 1.5}})
    with pytest.raises(AppError) as unscored:
        _ = parse_routes({"synthesis": {"default_model": "cheap/m"}}, catalog)

    ranked = await ranker.rank(
        RouteContext(tenant_id="org-1", slo="quality"),
        routes["extraction"],
        scored,
        PlanInput(query="q", candidates=tuple(scored), requirements=RouteRequirements()),
    )

    assert [ref.model_id for ref in ranked.ordered] == ["cheap/m", "strong/m"]
    assert (out_of_range.value.code, unscored.value.code) == (
        ErrorCode.INVALID_INPUT,
        ErrorCode.INVALID_INPUT,
    )
