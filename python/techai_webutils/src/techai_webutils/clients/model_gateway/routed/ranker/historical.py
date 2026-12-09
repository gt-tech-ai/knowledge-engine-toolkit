"""The ``historical`` ranker: Thompson sampling over per-task-class reward priors.

Each model's reward on the route's task class is a Beta posterior over the prior's mean
and sample count (``Beta(1 + mean*n, 1 + (1 - mean)*n)``). The ranker draws one reward per
candidate from a seeded generator and orders by the draws, so traffic drifts toward the
models that did better while the others keep being tried in proportion to the doubt.

It reorders its fallback's (``cost_aware``) output and never adds or drops a candidate,
so its order is always a permutation of the fallback's, and the fallback's rejections
stand. Without enough evidence (any candidate with no prior, or fewer than
``min_samples`` behind it) it returns the fallback's order unchanged, propensity 1.0.

The propensity is the share of ``propensity_draws`` further draws in which the chosen
first model also comes first, floored at ``1 / propensity_draws`` so an off-policy
estimate never divides by zero. The priors come from an injected ``PriorSource``,
reloaded every ``refresh_s`` seconds after ``warm`` and swapped in whole; a failed reload
keeps the last snapshot and counts ``historical_prior_refresh_failed``.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast, final

import numpy as np

from techai_webutils.core.types.routing import RankerPriors, RankResult
from techai_webutils.foundation.logger import get_logger

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from techai_webutils.clients.model_gateway.routed.ranker.builder import (
        PricedCandidateRanker,
    )
    from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
    from techai_webutils.core.interfaces.model_gateway import RouteContext
    from techai_webutils.core.interfaces.routing import PriorSource
    from techai_webutils.core.types.routing import CatalogEndpointRef, PlanInput, Route
    from techai_webutils.foundation.tokens.cost import PriceTable

logger = get_logger(__name__)

RANKER_VERSION_PREFIX = "historical@"
"""Prefixes the prior snapshot's version on every order this ranker samples."""

RANKER_EVENTS_METRIC = "routed_ranker_events_total"
"""The counter of ranker events by ``event``."""

PRIOR_REFRESH_FAILED = "historical_prior_refresh_failed"
"""The ``event`` counted when a prior reload fails (the last snapshot stays)."""


@dataclass(frozen=True, slots=True)
class HistoricalSettings:
    """The historical ranker's knobs (``ranker.historical`` in config)."""

    min_samples: int = 200
    """The fewest scored calls each candidate's prior needs before the ranker samples."""
    propensity_draws: int = 200
    """The Monte Carlo draws the propensity is estimated over (its floor is 1/this)."""
    refresh_s: float = 300.0
    """Seconds between prior reloads after ``warm``; 0 never polls."""
    seed: int | None = None
    """Seeds the sampler (a test or a replay); ``None`` seeds from the OS."""

    @classmethod
    def from_raw(cls, raw: Mapping[str, object]) -> HistoricalSettings:
        """Read the settings from a ``ranker.historical`` config block.

        Args:
            raw: The block; a missing key keeps its default.

        Returns:
            The settings.

        """
        seed, default = raw.get("seed"), cls()
        return cls(
            min_samples=int(cast("int", raw.get("min_samples", default.min_samples))),
            propensity_draws=max(
                1, int(cast("int", raw.get("propensity_draws", default.propensity_draws)))
            ),
            refresh_s=float(cast("float", raw.get("refresh_s", default.refresh_s))),
            seed=None if seed is None else int(cast("int", seed)),
        )


def historical_ranker(
    fallback: PricedCandidateRanker,
    source: PriorSource,
    raw: Mapping[str, object],
    metrics: MetricsProvider | None,
) -> HistoricalRanker:
    """Build the ranker from its ``ranker.historical`` config block (the builder's entry).

    Args:
        fallback: The ``cost_aware`` ranker it reorders.
        source: Loads the reward priors.
        raw: The ``historical`` block.
        metrics: Counts the ranker's events; None counts nothing.

    Returns:
        The ranker, with no priors loaded until ``warm`` or ``refresh``.

    """
    return HistoricalRanker(
        fallback, source, HistoricalSettings.from_raw(raw), metrics=metrics
    )


@final
class HistoricalRanker:
    """Reorders the fallback's candidates by Thompson draws over reward priors."""

    def __init__(
        self,
        fallback: PricedCandidateRanker,
        source: PriorSource,
        settings: HistoricalSettings | None = None,
        *,
        metrics: MetricsProvider | None = None,
    ) -> None:
        """Bind the fallback, the prior source and the settings; load nothing yet.

        Args:
            fallback: Orders and filters the candidates (``cost_aware``); its order
                stands when the evidence is thin.
            source: Loads the reward priors.
            settings: The knobs; the defaults when None.
            metrics: Counts ``routed_ranker_events_total``; None counts nothing.

        """
        self._fallback = fallback
        self._source = source
        self._settings = settings or HistoricalSettings()
        self._rng = np.random.default_rng(self._settings.seed)
        self._priors = RankerPriors(version="none")
        self._poller: asyncio.Task[None] | None = None
        self._events: MetricCounter | None = (
            metrics.counter(
                RANKER_EVENTS_METRIC, "Candidate ranker events by event.", ["event"]
            )
            if metrics is not None
            else None
        )

    async def refresh(self) -> None:
        """Reload the priors and swap them in whole; keep the last snapshot on failure."""
        try:
            priors = await self._source.load()
        except Exception:
            logger.exception("ranker prior reload failed; keeping the last snapshot")
            if self._events is not None:
                self._events.increment(event=PRIOR_REFRESH_FAILED)
            return
        self._priors = priors

    async def warm(self) -> None:
        """Load the priors once, then reload them every ``refresh_s`` seconds.

        A store outage at start-up is not fatal: the ranker ranks in its fallback's
        order until a reload succeeds.
        """
        await self.refresh()
        if self._settings.refresh_s > 0 and self._poller is None:
            self._poller = asyncio.create_task(self._poll())

    async def aclose(self) -> None:
        """Stop reloading the priors."""
        if self._poller is None:
            return
        _ = self._poller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._poller
        self._poller = None

    async def _poll(self) -> None:
        """Refresh every ``refresh_s`` seconds until cancelled."""
        while True:
            await asyncio.sleep(self._settings.refresh_s)
            await self.refresh()

    async def rank(
        self,
        ctx: RouteContext,
        route: Route,
        candidates: Sequence[CatalogEndpointRef],
        route_input: PlanInput,
    ) -> RankResult:
        """Return the fallback's candidates in sampled order.

        Args:
            ctx: The request's routing context.
            route: The route being planned (its name is the task class).
            candidates: The endpoints the policy filter allowed.
            route_input: The request's size and requirements.

        Returns:
            The sampled order, or the fallback's when the evidence is thin.

        """
        base = await self._fallback.rank(ctx, route, candidates, route_input)
        return self._sample(route, base)

    async def rank_priced(
        self,
        ctx: RouteContext,
        route: Route,
        candidates: Sequence[CatalogEndpointRef],
        route_input: PlanInput,
        prices: PriceTable,
    ) -> RankResult:
        """Return the fallback's candidates, costed from ``prices``, in sampled order.

        Args:
            ctx: The request's routing context.
            route: The route being planned (its name is the task class).
            candidates: The endpoints the policy filter allowed.
            route_input: The request's size and requirements.
            prices: This request's prices (the fallback reads them).

        Returns:
            The sampled order, or the fallback's when the evidence is thin.

        """
        base = await self._fallback.rank_priced(
            ctx, route, candidates, route_input, prices
        )
        return self._sample(route, base)

    def _sample(self, route: Route, base: RankResult) -> RankResult:
        """Reorder ``base`` by one Thompson draw and estimate its propensity.

        Args:
            route: The route (its name keys the priors).
            base: The fallback's result.

        Returns:
            The sampled result, or ``base`` when any candidate lacks evidence.

        """
        priors = self._priors
        rows = [priors.rewards.get((route.name, ref.model_id)) for ref in base.ordered]
        settings = self._settings
        if not rows or any(
            row is None or row.samples < settings.min_samples for row in rows
        ):
            return base
        means = np.clip([row.mean for row in rows if row is not None], 0.0, 1.0)
        counts = np.array([row.samples for row in rows if row is not None], dtype=float)
        draws = self._rng.beta(
            1.0 + means * counts,
            1.0 + (1.0 - means) * counts,
            size=(1 + settings.propensity_draws, len(rows)),
        )
        rounds = cast("list[list[float]]", draws.tolist())
        first = rounds[0]
        # Python's sort is stable: a tie keeps the fallback's order.
        positions = sorted(range(len(first)), key=lambda j: -first[j])
        wins = sum(
            1
            for row in rounds[1:]
            if max(range(len(row)), key=row.__getitem__) == positions[0]
        )
        return RankResult(
            ordered=tuple(base.ordered[i] for i in positions),
            rejections=base.rejections,
            propensity=max(wins, 1) / settings.propensity_draws,
            version=RANKER_VERSION_PREFIX + priors.version,
        )
