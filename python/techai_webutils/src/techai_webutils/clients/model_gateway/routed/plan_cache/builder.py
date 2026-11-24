"""Config-selected ``RoutePlanCache`` factory (``noop`` or ``redis``)."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from techai_webutils.clients.model_gateway.routed.plan_cache.noop import (
    NoopRoutePlanCache,
)
from techai_webutils.clients.model_gateway.routed.plan_cache.redis import (
    RedisRoutePlanCache,
)
from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from techai_webutils.clients.model_gateway.routed.settings import PlanCacheSettings
    from techai_webutils.core.interfaces.cache import Cache
    from techai_webutils.core.interfaces.metrics import MetricsProvider
    from techai_webutils.core.interfaces.routing import RoutePlanCache

PLAN_CACHE_METRIC = "routed_plan_cache_total"
"""The counter of sticky-plan lookups and writes by ``result`` (the gateway counts
``hit``, ``miss``, ``invalidated`` and ``skipped_provisional``; a backend ``error``)."""


class PlanCacheKind(StrEnum):
    """The plan-cache backends."""

    NOOP = "noop"
    """Keeps nothing: every call plans afresh (the default)."""
    REDIS = "redis"
    """JSON plans in the injected ``Cache``, invalidated per org by generation."""


def plan_cache_from_config(
    settings: PlanCacheSettings,
    *,
    cache: Cache | None = None,
    metrics: MetricsProvider | None = None,
) -> RoutePlanCache:
    """Build the plan cache ``settings.kind`` selects.

    Args:
        settings: The plan cache's settings block.
        cache: The KE cache the ``redis`` kind stores through.
        metrics: Emits ``routed_plan_cache_total``; ``None`` emits nothing.

    Returns:
        The plan cache.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind, or ``redis`` with no cache.

    """
    if settings.kind == PlanCacheKind.NOOP:
        return NoopRoutePlanCache()
    if settings.kind == PlanCacheKind.REDIS:
        if cache is None:
            msg = "redis plan cache requires a cache"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        counter = (
            None
            if metrics is None
            else metrics.counter(
                PLAN_CACHE_METRIC, "Sticky-plan cache results.", ["result"]
            )
        )
        return RedisRoutePlanCache(cache, ttl_s=settings.ttl_s, counter=counter)
    msg = f"unknown plan cache kind: {settings.kind!r}"
    raise AppError(ErrorCode.INVALID_INPUT, msg)
