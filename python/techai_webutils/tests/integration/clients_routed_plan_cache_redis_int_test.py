"""Integration tests for the ``redis`` sticky-plan cache against a real Redis.

The unit suite covers the generation folding and the error-to-miss path with a mocked
``Cache``; this suite proves the TTL and the generation-based invalidation against a
live server, which a mock cannot.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from techai_webutils.clients.model_gateway.routed.plan_cache import (
    PlanCacheKind,
    plan_cache_from_config,
)
from techai_webutils.clients.model_gateway.routed.settings import PlanCacheSettings
from techai_webutils.core.types.routing import (
    ConversationHintKey,
    PlanCacheKey,
    StickyPlan,
)

if TYPE_CHECKING:
    from techai_webutils.clients.cache.redis import RedisCache

_PLAN = StickyPlan(route="synthesis", endpoints=("anthropic/sonnet@primary",))
"""The plan each test stores."""

_CONVERSATION = "conv-1"
"""The conversation every key in these tests belongs to."""


def _key(request: pytest.FixtureRequest, org: str = "org-1") -> PlanCacheKey:
    """Return a test-scoped plan key, so tests sharing one Redis never collide.

    Args:
        request: The test's pytest request.
        org: The organization the key belongs to.

    Returns:
        The key.

    """
    return PlanCacheKey(
        org_id=f"{request.node.name}-{org}",
        workspace_id="ws-1",
        conversation_id=_CONVERSATION,
        task_class="synthesis",
        requirements_hash="h",
        policy_version=1,
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redis_plan_cache_round_trip_and_ttl(
    redis_cache: RedisCache, request: pytest.FixtureRequest
) -> None:
    """Test that a stored plan reads back and is gone once its TTL passes.

    **Why this test is important:**
      - A sticky plan must stop sticking after its TTL even when nothing invalidates
        it; only a real server proves the expiry.

    **What it tests:**
      - ``put`` then ``get`` returns the stored plan
      - after the one-second TTL the same ``get`` misses

    Args:
        redis_cache: A RedisCache bound to the live container, in ERROR mode.
        request: The test's pytest request.

    """
    plan_cache = plan_cache_from_config(
        PlanCacheSettings(kind=PlanCacheKind.REDIS, ttl_s=1), cache=redis_cache
    )
    key = _key(request)

    await plan_cache.put(key, _PLAN)
    stored = await plan_cache.get(key)
    await asyncio.sleep(1.5)

    assert stored == _PLAN
    assert await plan_cache.get(key) is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redis_plan_cache_invalidate(
    redis_cache: RedisCache, request: pytest.FixtureRequest
) -> None:
    """Test that invalidating an org drops its plans and hints, and only its own.

    **Why this test is important:**
      - A breaker opening or a policy change invalidates the org; a plan that survived
        would keep a conversation on a model the org can no longer use.

    **What it tests:**
      - after ``invalidate(org)`` the org's plan and its conversation hint miss
      - another org's plan is still served
      - a plan written after the invalidation is served

    Args:
        redis_cache: A RedisCache bound to the live container, in ERROR mode.
        request: The test's pytest request.

    """
    plan_cache = plan_cache_from_config(
        PlanCacheSettings(kind=PlanCacheKind.REDIS), cache=redis_cache
    )
    key, other = _key(request), _key(request, org="org-2")
    hint = ConversationHintKey(org_id=key.org_id, conversation_id=_CONVERSATION)
    await plan_cache.put(key, _PLAN)
    await plan_cache.put(hint, StickyPlan(route="lookup"))
    await plan_cache.put(other, _PLAN)

    await plan_cache.invalidate(key.org_id)

    assert await plan_cache.get(key) is None
    assert await plan_cache.get(hint) is None
    assert await plan_cache.get(other) == _PLAN
    await plan_cache.put(key, _PLAN)
    assert await plan_cache.get(key) == _PLAN
