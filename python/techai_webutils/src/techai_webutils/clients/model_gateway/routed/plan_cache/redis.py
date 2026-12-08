"""The ``redis`` plan cache: sticky plans as JSON in the injected KE ``Cache``.

A plan is stored under ``<key>#<generation>`` with the configured TTL, where the
generation is the value of ``routed:plangen:<org>`` (``g0`` while unset).
``invalidate(org)`` writes a fresh random generation, so every plan the org had is
unreachable at once and ages out by its TTL; the generation key lives one TTL, which
outlasts every plan written under the generation before it.

Every failure (the ``Cache`` raising a coded or socket error, a corrupt stored plan) is
logged with its code,
counted ``routed_plan_cache_total{result=error}`` and treated as a miss. Timeouts and
retries are the ``Cache``'s decorators', applied at the composition root.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, final, override

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.routing import RoutePlanCache
from techai_webutils.core.types.routing import StickyPlan
from techai_webutils.foundation.logger.logger import get_logger

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.cache import Cache
    from techai_webutils.core.interfaces.metrics import MetricCounter
    from techai_webutils.core.interfaces.routing import CacheKey

GENERATION_PREFIX = "routed:plangen:"
"""The key prefix of an organization's plan generation."""

_INITIAL_GENERATION = "g0"
"""The generation of an organization that was never invalidated."""

_FAILURES = (AppError, OSError)
"""What a miss absorbs: a ``Cache`` failure (coded, or a socket error) and a corrupt
stored plan (``StickyPlan.from_json``'s ``INVALID_INPUT``)."""


@final
class RedisRoutePlanCache(RoutePlanCache):
    """Stores sticky plans in a ``Cache``, invalidated per organization by generation."""

    def __init__(
        self, cache: Cache, *, ttl_s: int, counter: MetricCounter | None = None
    ) -> None:
        """Bind the store, the TTL and the error counter.

        Args:
            cache: The KE cache the plans are stored in (Redis in production).
            ttl_s: Seconds a plan (and a generation) lives.
            counter: ``routed_plan_cache_total``; ``None`` counts nothing.

        """
        self._cache = cache
        self._ttl_s = ttl_s
        self._counter = counter
        self._logger = get_logger("routed.plan_cache")

    @override
    async def get(self, key: CacheKey) -> StickyPlan | None:
        """Return the plan stored under ``key`` in its org's current generation.

        Args:
            key: Where the plan is stored.

        Returns:
            The plan, or ``None`` when absent or on any failure (counted).

        """
        try:
            raw = await self._cache.get(await self._versioned(key))
            return None if raw is None else StickyPlan.from_json(raw)
        except _FAILURES as exc:
            self._failed("get", exc)
            return None

    @override
    async def put(self, key: CacheKey, plan: StickyPlan) -> None:
        """Store ``plan`` under ``key`` in its org's current generation.

        Args:
            key: Where the plan is stored.
            plan: The plan.

        """
        try:
            versioned = await self._versioned(key)
            await self._cache.set(versioned, plan.to_json(), ttl_seconds=self._ttl_s)
        except _FAILURES as exc:
            self._failed("put", exc)

    @override
    async def invalidate(self, scope: str) -> None:
        """Move ``scope``'s generation, so none of its stored plans is read again.

        Args:
            scope: The organization whose plans go.

        """
        generation = f"g{uuid.uuid4().hex}".encode()
        try:
            await self._cache.set(
                GENERATION_PREFIX + scope, generation, ttl_seconds=self._ttl_s
            )
        except _FAILURES as exc:
            self._failed("invalidate", exc)

    async def _versioned(self, key: CacheKey) -> str:
        """Return ``key``'s storage string in its org's current generation.

        Args:
            key: The key.

        Returns:
            ``<key>#<generation>``.

        """
        raw = await self._cache.get(GENERATION_PREFIX + key.scope)
        generation = _INITIAL_GENERATION if raw is None else raw.decode()
        return f"{key.render()}#{generation}"

    def _failed(self, op: str, exc: AppError | OSError) -> None:
        """Log and count a failure; the caller treats it as a miss.

        Args:
            op: The operation that failed.
            exc: What it raised.

        """
        code = exc.code if isinstance(exc, AppError) else ErrorCode.UNAVAILABLE
        self._logger.warning("plan cache failed", op=op, error_code=str(code))
        if self._counter is not None:
            self._counter.inc(result="error")
