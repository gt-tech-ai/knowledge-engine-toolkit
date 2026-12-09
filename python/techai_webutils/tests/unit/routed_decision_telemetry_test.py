"""Unit tests for the served-call telemetry on ``RouteDecision`` (54.5).

The gateway is the real ``RoutedGateway`` over the fixture catalog; the providers are
stub providers whose calls are mocked (the model API is the external boundary) and the
clock is mocked where a latency is asserted.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest

from techai_webutils.clients.llm.stub import StubLlmProvider
from techai_webutils.clients.model_gateway import (
    GatewayConfig,
    GatewayKind,
    RoutedConfig,
    new_model_gateway_from_config,
)
from techai_webutils.clients.model_gateway.builder import ModelGatewayDependencies
from techai_webutils.clients.model_gateway.routed import RoutedGateway
from techai_webutils.core.errors import UnavailableError
from techai_webutils.core.interfaces.llm import LLMMessage, LLMResponse, StreamUsage
from techai_webutils.core.interfaces.model_gateway import (
    RouteContext,
    current_route_decision,
)
from techai_webutils.foundation.tokens.cost import ModelPrice, PriceTable

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

    from techai_webutils.core.types.llm import LlmConfig

_MESSAGES = [LLMMessage(role="user", content="what is the refund window")]
_CTX = RouteContext(tenant_id="org-1", step="generate")
_PRICES = PriceTable(
    prices={
        "anthropic/sonnet": ModelPrice(Decimal("0.003"), Decimal("0.015"), Decimal(0)),
        "anthropic/haiku": ModelPrice(Decimal("0.001"), Decimal("0.005"), Decimal(0)),
    },
    version="test",
)
_CLOCK = "techai_webutils.clients.model_gateway.routed.gateway.monotonic"
"""The gateway's clock (patched where a latency is asserted)."""
_NONE_FAILING: frozenset[str] = frozenset()
"""No endpoint fails."""


def _gateway(
    catalog_raw: dict[str, object],
    routes_raw: dict[str, object],
    failing: frozenset[str] = _NONE_FAILING,
    stages: Mapping[str, Mapping[str, object]] | None = None,
) -> RoutedGateway:
    """Build a priced routed gateway whose ``failing`` endpoints raise ``UNAVAILABLE``.

    Every other endpoint answers 120 input and 30 output tokens.

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).
        failing: The stub models (``sonnet-use1``, …) that fail.
        stages: The ``ranker`` and ``policy_store`` blocks, when not the defaults.

    Returns:
        The gateway.

    """

    def factory(llm: LlmConfig) -> StubLlmProvider:
        """Build a stub provider with a mocked completion.

        Args:
            llm: The endpoint's settings.

        Returns:
            The provider.

        """
        provider = StubLlmProvider(llm.model)
        if llm.model in failing:
            provider.complete = AsyncMock(side_effect=UnavailableError("throttled"))
        else:
            provider.complete = AsyncMock(
                return_value=LLMResponse(
                    content="ok",
                    model=llm.model,
                    input_tokens=120,
                    output_tokens=30,
                    finish_reason="stop",
                )
            )
        return provider

    gateway = new_model_gateway_from_config(
        GatewayConfig(
            kind=GatewayKind.ROUTED,
            routed=RoutedConfig(
                catalog=catalog_raw,
                routes=routes_raw,
                ranker=(stages or {}).get("ranker", {}),
                policy_store=(stages or {}).get("policy_store", {}),
            ),
        ),
        options=ModelGatewayDependencies(
            provider_factory=factory,
            context_provider=lambda: _CTX,
            priced_ids=None,
            prices=_PRICES,
        ),
    )
    assert isinstance(gateway, RoutedGateway)
    return gateway


@pytest.mark.asyncio
async def test_decision_fills_actual_cost_tokens_latency_outcome(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a served call's decision carries what it cost and how it went.

    **Why this test is important:**
      - The historical ranker learns from these decisions; a decision without its
        tokens, priced cost, latency, outcome, served rank or the ranker's propensity
        cannot be used to evaluate or train a routing policy.

    **What it tests:**
      - a call served by the first candidate records 120 in / 30 out tokens, the
        priced cost (120 x 0.003 + 30 x 0.015 per 1k = 0.00081), a 250 ms latency
        from the mocked clock, no TTFT (not streamed), ``ok``, served rank 0, the
        deterministic ranker's propensity 1.0 and its version
      - a call whose primary fails records served rank 1
      - a call every endpoint fails is still recorded, as ``failed``

    Args:
        catalog_raw: The model catalog fixture.
        routes_raw: The route table fixture.

    """
    with patch(_CLOCK, side_effect=[10.0, 10.25]):
        _ = await _gateway(catalog_raw, routes_raw).complete(_MESSAGES)
    served = current_route_decision()
    _ = await _gateway(catalog_raw, routes_raw, frozenset({"sonnet-use1"})).complete(
        _MESSAGES
    )
    failover = current_route_decision()
    every = frozenset({"sonnet-use1", "sonnet-usw2", "haiku-use1"})
    with pytest.raises(UnavailableError):
        _ = await _gateway(catalog_raw, routes_raw, every).complete(_MESSAGES)
    failed = current_route_decision()

    assert served is not None
    assert (served.tokens_in, served.tokens_out, served.tokens) == (120, 30, 150)
    assert served.actual_cost == Decimal("0.00081")
    assert (served.latency_ms, served.ttft_ms) == (250, None)
    assert (served.outcome, served.served_rank) == ("ok", 0)
    assert (served.selection_propensity, served.ranker_version) == (1.0, "static_order")
    assert failover is not None
    assert (failover.outcome, failover.served_rank) == ("ok", 1)
    assert failed is not None
    assert (failed.outcome, failed.tokens, failed.actual_cost) == ("failed", 0, None)


@pytest.mark.asyncio
async def test_stream_records_ttft_and_a_cancelled_stream(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a stream records its time to first token, and a cancel is recorded.

    **Why this test is important:**
      - Time to first token is what a streaming user waits on; a stream the client
        abandons is a different outcome from one that finished, and dropping it would
        bias every latency and cost figure toward the calls people waited for.

    **What it tests:**
      - a stream whose first item arrives 80 ms after planning and ends 300 ms after
        it records TTFT 80 and latency 300, outcome ``ok`` and its usage tokens
      - a stream closed after its first item records ``cancelled``

    Args:
        catalog_raw: The model catalog fixture.
        routes_raw: The route table fixture.

    """

    async def items() -> AsyncIterator[str | StreamUsage]:
        """Yield two chunks and the usage.

        Yields:
            The stream's items.

        """
        for chunk in ("a", "b"):
            await asyncio.sleep(0)
            yield chunk
        yield StreamUsage(
            model="sonnet-use1", input_tokens=50, output_tokens=7, finish_reason="stop"
        )

    gateway = _gateway(catalog_raw, routes_raw)
    with (
        patch.object(
            StubLlmProvider, "stream_with_usage", side_effect=lambda *_: items()
        ),
        patch(_CLOCK, side_effect=[1.0, 1.08, 1.3]),
    ):
        _ = [chunk async for chunk in await gateway.stream(_MESSAGES)]
    done = current_route_decision()
    with (
        patch.object(
            StubLlmProvider, "stream_with_usage", side_effect=lambda *_: items()
        ),
        patch(_CLOCK, side_effect=[1.0, 1.08, 1.1]),
    ):
        stream = await gateway.stream(_MESSAGES)
        _ = await anext(stream)
        await stream.aclose()
    cancelled = current_route_decision()

    assert done is not None
    assert (done.ttft_ms, done.latency_ms, done.outcome) == (80, 300, "ok")
    assert (done.tokens_in, done.tokens_out) == (50, 7)
    assert cancelled is not None
    assert cancelled.outcome == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("routed", "decider", "version"),
    [
        ({"ranker": {"kind": "cost_aware"}}, "local", "cost_aware"),
        (
            {
                "policy_store": {
                    "kind": "config",
                    "policies": {"org-1": {"pins": {"generate": "anthropic/haiku"}}},
                }
            },
            "admin_pin",
            "",
        ),
    ],
    ids=["cost_aware", "admin_pin"],
)
async def test_deterministic_rankers_and_non_ranker_deciders_log_propensity_one(
    catalog_raw: dict[str, object],
    routes_raw: dict[str, object],
    routed: dict[str, dict[str, object]],
    decider: str,
    version: str,
) -> None:
    """Test that a decision no sampling ranker made logs propensity 1.0.

    **Why this test is important:**
      - Off-policy evaluation divides by the propensity; a missing or zero propensity
        on a deterministic decision would drop it from, or blow it up in, every
        estimate the historical ranker is judged by.

    **What it tests:**
      - the ``cost_aware`` ranker's decision logs propensity 1.0 and its version
      - an admin pin (no ranker ran) logs propensity 1.0 and no ranker version

    Args:
        catalog_raw: The model catalog fixture.
        routes_raw: The route table fixture.
        routed: The routing overrides for the case.
        decider: The decider expected on the decision.
        version: The ranker version expected on the decision.

    """
    _ = await _gateway(catalog_raw, routes_raw, stages=routed).complete(_MESSAGES)
    decision = current_route_decision()

    assert decision is not None
    assert (decision.decider, decision.selection_propensity) == (decider, 1.0)
    assert decision.ranker_version == version
