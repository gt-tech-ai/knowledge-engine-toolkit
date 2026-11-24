"""The ``noop`` plan cache: keeps nothing, so every call plans afresh (the default)."""

from __future__ import annotations

from typing import TYPE_CHECKING, final, override

from techai_webutils.core.interfaces.routing import RoutePlanCache

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.routing import CacheKey
    from techai_webutils.core.types.routing import StickyPlan


@final
class NoopRoutePlanCache(RoutePlanCache):
    """Drops every plan and misses every lookup."""

    @override
    async def get(self, key: CacheKey) -> StickyPlan | None:
        """Miss.

        Args:
            key: Where the plan would be stored.

        Returns:
            ``None``.

        """
        del key
        return None

    @override
    async def put(self, key: CacheKey, plan: StickyPlan) -> None:
        """Drop ``plan``.

        Args:
            key: Where the plan would be stored.
            plan: The plan.

        """
        del key, plan

    @override
    async def invalidate(self, scope: str) -> None:
        """Do nothing (nothing is stored).

        Args:
            scope: The organization whose plans would go.

        """
        del scope
