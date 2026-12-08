"""Unit tests for the ``historical`` ranker (Thompson sampling over reward priors).

The fallback is the real ``static_order`` ranker; the prior source (the store the
priors are materialized in) is the mocked boundary.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from techai_webutils.clients.model_gateway.routed.ranker import (
    candidate_ranker_from_config,
)
from techai_webutils.clients.model_gateway.routed.ranker.builder import (
    HistoricalDependencies,
)
from techai_webutils.clients.model_gateway.routed.ranker.historical import (
    PRIOR_REFRESH_FAILED,
    HistoricalRanker,
    HistoricalSettings,
)
from techai_webutils.clients.model_gateway.routed.ranker.static_order import (
    StaticOrderRanker,
)
from techai_webutils.core.errors import ErrorCode, UnavailableError
from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
from techai_webutils.core.interfaces.model_gateway import RouteContext
from techai_webutils.core.types.routing import (
    Capabilities,
    CatalogEndpointRef,
    PlanInput,
    RankerPriors,
    RewardPrior,
    Route,
)

_CTX = RouteContext(tenant_id="org-1", step="extract")
_ROUTE = Route(name="extract", default_model="m/0")
_DRAWS = 200


def _refs(count: int) -> tuple[CatalogEndpointRef, ...]:
    """Return ``count`` candidates, ``m/0`` … ``m/<count-1>``.

    Args:
        count: How many.

    Returns:
        The candidates, in catalog order.

    """
    return tuple(
        CatalogEndpointRef(
            model_id=f"m/{i}",
            endpoint="e",
            capabilities=Capabilities(context_tokens=100_000, max_output=4096),
            quality=0.5,
            ttft_ms=500,
            region="us-east-1",
            zero_retention=True,
        )
        for i in range(count)
    )


def _priors(means: list[float], samples: int, version: str = "p1") -> RankerPriors:
    """Return priors for ``m/0`` … under ``extract``, each with ``samples`` samples.

    Args:
        means: Each model's mean reward.
        samples: The samples behind each mean.
        version: The snapshot version.

    Returns:
        The priors.

    """
    return RankerPriors(
        version=version,
        rewards={
            ("extract", f"m/{i}"): RewardPrior(mean=mean, samples=samples)
            for i, mean in enumerate(means)
        },
    )


async def _ranker(
    load: AsyncMock, metrics: MagicMock | None = None, *, seed: int = 7
) -> HistoricalRanker:
    """Return a historical ranker over ``static_order``, refreshed once.

    Args:
        load: The prior source's ``load``.
        metrics: The metrics provider (mocked), if any.
        seed: The sampler's seed.

    Returns:
        The ranker.

    """
    source = MagicMock()
    source.load = load
    ranker = HistoricalRanker(
        StaticOrderRanker(),
        source,
        HistoricalSettings(
            min_samples=200, propensity_draws=_DRAWS, refresh_s=0, seed=seed
        ),
        metrics=metrics,
    )
    await ranker.refresh()
    return ranker


async def _rank(ranker: HistoricalRanker, count: int) -> tuple[list[str], float, str]:
    """Rank ``count`` candidates and return the model order, propensity and version.

    Args:
        ranker: The ranker.
        count: How many candidates.

    Returns:
        The model ids best first, the propensity and the ranker version.

    """
    refs = _refs(count)
    result = await ranker.rank(_CTX, _ROUTE, refs, PlanInput(query="", candidates=refs))
    return [ref.model_id for ref in result.ordered], result.propensity, result.version


@settings(max_examples=100, deadline=None)
@given(
    means=st.lists(st.floats(min_value=0, max_value=1), min_size=1, max_size=5),
    seed=st.integers(min_value=0, max_value=2**31),
)
def test_historical_order_is_a_permutation_with_a_bounded_propensity(
    means: list[float], seed: int
) -> None:
    """Test that every sampled order is a permutation and its propensity is bounded.

    **Why this test is important:**
      - A ranker that drops or repeats a candidate changes what the gateway may fail
        over to; a propensity of 0 (or above 1) divides off-policy estimates by zero
        (or shrinks them) for every decision it logged.

    **What it tests:**
      - for any reward means with enough samples and any seed, the order holds each
        candidate exactly once and the propensity lies in ``[1/draws, 1]``

    Args:
        means: The candidates' reward means.
        seed: The sampling seed.

    """
    ranker = asyncio.run(_ranker(AsyncMock(return_value=_priors(means, 500)), seed=seed))

    order, propensity, version = asyncio.run(_rank(ranker, len(means)))

    assert sorted(order) == [f"m/{i}" for i in range(len(means))]
    assert 1 / _DRAWS <= propensity <= 1.0
    assert version == "historical@p1"


@pytest.mark.asyncio
async def test_historical_prefers_the_better_reward_and_falls_back_without_evidence() -> (
    None
):
    """Test that a well-evidenced better model leads, and thin evidence changes nothing.

    **Why this test is important:**
      - The ranker exists to move traffic to the models that did better on a task
        class; acting on a few samples (or none) would route on noise.

    **What it tests:**
      - with ``m/2`` at 0.95 and the others at 0.1 (10 000 samples each), ``m/2`` is
        first with propensity 1.0
      - with one model under ``min_samples``, the order is the fallback's, propensity
        1.0, version ``static_order``
      - with no priors loaded, the same
    """
    strong = await _ranker(AsyncMock(return_value=_priors([0.1, 0.1, 0.95], 10_000)))
    thin = await _ranker(
        AsyncMock(
            return_value=RankerPriors(
                version="p1",
                rewards={
                    ("extract", "m/0"): RewardPrior(mean=0.1, samples=500),
                    ("extract", "m/1"): RewardPrior(mean=0.9, samples=50),
                },
            )
        )
    )
    empty = await _ranker(AsyncMock(return_value=RankerPriors(version="p0", rewards={})))

    order, propensity, _ = await _rank(strong, 3)

    assert (order[0], propensity) == ("m/2", 1.0)
    assert await _rank(thin, 2) == (["m/0", "m/1"], 1.0, "static_order")
    assert await _rank(empty, 2) == (["m/0", "m/1"], 1.0, "static_order")


@pytest.mark.asyncio
async def test_failed_refresh_keeps_the_last_priors_and_counts() -> None:
    """Test that a prior source outage keeps the last good view.

    **Why this test is important:**
      - A store blip must not flip every request back to the fallback order (or fail
        it); the ranker keeps planning on the priors it has and the failure shows on
        a counter.

    **What it tests:**
      - after a good load then an ``UNAVAILABLE`` one, ``m/2`` still leads under the
        first snapshot's version, and the failure counter was incremented once
      - the builder builds the kind from config and refuses it without a prior source
    """
    counter = MagicMock(spec=MetricCounter)
    metrics = MagicMock(spec=MetricsProvider)
    metrics.counter = MagicMock(return_value=counter)
    increment = MagicMock()
    counter.increment = increment
    load = AsyncMock(
        side_effect=[_priors([0.1, 0.1, 0.95], 10_000), UnavailableError("store down")]
    )
    ranker = await _ranker(load, metrics)

    await ranker.refresh()
    order, _, version = await _rank(ranker, 3)
    built = candidate_ranker_from_config(
        {"kind": "historical", "historical": {"min_samples": 50}},
        historical=HistoricalDependencies(priors=MagicMock()),
    )

    assert (order[0], version) == ("m/2", "historical@p1")
    increment.assert_called_once_with(event=PRIOR_REFRESH_FAILED)
    assert isinstance(built, HistoricalRanker)
    with pytest.raises(Exception, match="prior source") as missing:
        _ = candidate_ranker_from_config({"kind": "historical"})
    assert getattr(missing.value, "code", None) == ErrorCode.INVALID_INPUT
