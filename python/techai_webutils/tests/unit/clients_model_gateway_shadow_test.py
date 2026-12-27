"""Unit tests for shadow routing: an alternative plan computed alongside the live one."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock

import pytest

from techai_webutils.clients.llm.stub import StubLlmProvider
from techai_webutils.clients.model_gateway import (
    GatewayConfig,
    GatewayKind,
    RoutedConfig,
    new_model_gateway_from_config,
)
from techai_webutils.clients.model_gateway.builder import ModelGatewayDependencies
from techai_webutils.core.interfaces.fact_publisher import FactPublisher
from techai_webutils.core.interfaces.llm import LLMMessage
from techai_webutils.core.interfaces.model_gateway import RouteContext
from techai_webutils.foundation.tokens.cost import ModelPrice, PriceTable
from tests.json_path import dig

if TYPE_CHECKING:
    from techai_webutils.core.types.fact import Fact
    from techai_webutils.core.types.llm import LlmConfig

_PRICES = PriceTable(
    prices={
        model: ModelPrice(Decimal(price), Decimal(price), Decimal(price))
        for model, price in (
            ("anthropic/sonnet", 3),
            ("anthropic/haiku", 1),
            ("meta/small", 0),
        )
    },
    version="test",
)


@pytest.mark.asyncio
async def test_shadow_run_makes_no_model_call_and_emits_shadow_fact(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a shadow policy plans alongside the live one without serving anything.

    **Why this test is important:**
      - Shadow routing is how a new policy is compared before cutover; it must never call
        a model or delay the live answer.

    **What it tests:**
      - the live call is served by Sonnet (static order) while a ``cost_aware``/``cost``
        shadow plans Haiku, the cheaper model of the route's tier (the small model is
        cheaper still, but outside the tier)
      - exactly one model call is made (the live one)
      - two facts are published: the live decision and a ``shadow=true`` one naming the
        shadow's choice

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    facts = MagicMock(spec=FactPublisher)
    built: list[StubLlmProvider] = []

    def factory(llm: LlmConfig) -> StubLlmProvider:
        """Build a stub provider and keep it.

        Args:
            llm: The endpoint's settings.

        Returns:
            The provider.

        """
        provider = StubLlmProvider(llm.model)
        built.append(provider)
        return provider

    ctx = RouteContext(tenant_id="org-1", step="generate", slo="cost")
    gateway = new_model_gateway_from_config(
        GatewayConfig(
            kind=GatewayKind.ROUTED,
            routed=RoutedConfig(
                catalog=catalog_raw,
                routes=routes_raw,
                sink={"kind": "analytics"},
                shadow={"ranker": {"kind": "cost_aware"}},
                policy_store={"policies": {"org-1": {"allow_off_cloud": True}}},
            ),
        ),
        options=ModelGatewayDependencies(
            provider_factory=factory,
            context_provider=lambda: ctx,
            prices=_PRICES,
            facts=facts,
        ),
    )

    async with gateway:
        response = await gateway.complete([LLMMessage(role="user", content="q")])

    shadow_flags = [
        cast("dict[str, object]", call.args[0][0].dims)["shadow"]
        for call in cast("list[object]", cast("MagicMock", facts.publish).call_args_list)
    ]
    shadow_fact = cast(
        "MagicMock",
        next(
            dig(cast("list[object]", call.args), 0, 0)
            for call in cast(
                "list[object]", cast("MagicMock", facts.publish).call_args_list
            )
            if cast("dict[str, object]", call.args[0][0].dims)["shadow"] == "true"
        ),
    )
    assert response.model == "sonnet-use1"
    assert [p.model_name() for p in built] == ["sonnet-use1"]
    assert sorted(map(str, shadow_flags)) == ["false", "true"]
    assert cast("dict[str, object]", shadow_fact.dims)["model_id"] == "anthropic/haiku"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        ("static_order", "anthropic/sonnet", "true", 0.0),
        ("cost_aware", "anthropic/haiku", "false", -3.024),
    ],
    ids=["agreement", "disagreement"],
)
async def test_shadow_decision_records_agreement_and_the_priced_cost_delta(
    catalog_raw: dict[str, object],
    routes_raw: dict[str, object],
    case: tuple[str, str, str, float],
) -> None:
    """Test that a shadow decision says whether it agreed and what it would have cost.

    **Why this test is important:**
      - A shadow policy is promoted on how often it agrees with the live one and what
        its disagreements would save; a shadow fact without both cannot be judged.

    **What it tests:**
      - a ``static_order`` shadow picks the live model (Sonnet): ``agreed`` true, cost
        delta 0
      - a ``cost_aware`` shadow under the ``cost`` objective picks Haiku, the cheaper
        model of the route's tier: ``agreed`` false, cost delta = (1000 prompt tokens
        plus the 512 expected completion tokens) x (1 - 3) per 1k = -3.024

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).
        case: The shadow's ranker, and the model, agreement and delta it records.

    """
    ranker, model_id, agreed, cost_delta = case
    facts = MagicMock(spec=FactPublisher)
    ctx = RouteContext(tenant_id="org-1", step="generate", slo="cost")
    gateway = new_model_gateway_from_config(
        GatewayConfig(
            kind=GatewayKind.ROUTED,
            routed=RoutedConfig(
                catalog=catalog_raw,
                routes=routes_raw,
                sink={"kind": "analytics"},
                shadow={"ranker": {"kind": ranker}},
                policy_store={"policies": {"org-1": {"allow_off_cloud": True}}},
            ),
        ),
        options=ModelGatewayDependencies(
            provider_factory=lambda llm: StubLlmProvider(llm.model),
            context_provider=lambda: ctx,
            prices=_PRICES,
            facts=facts,
        ),
    )

    async with gateway:
        _ = await gateway.complete([LLMMessage(role="user", content="x" * 4000)])

    published = [
        cast("Fact", dig(cast("list[object]", call.args), 0, 0))
        for call in cast("list[object]", cast("MagicMock", facts.publish).call_args_list)
    ]
    shadow = next(fact for fact in published if fact.dims["shadow"] == "true")
    assert (shadow.dims["model_id"], shadow.dims["agreed"]) == (model_id, agreed)
    assert shadow.measures["cost_delta"] == pytest.approx(cost_delta)
