"""Unit tests for the routed gateway's sticky-plan cache (``routed/plan_cache``).

The ``noop`` kind and the factory are exercised directly; the ``redis`` kind runs over an
autospec mock of the KE ``Cache`` interface (its real round trip is the integration
suite's ``clients_routed_plan_cache_redis_int_test.py``).
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, cast, final
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from techai_webutils.clients.model_gateway.routed.plan_cache import (
    PlanCacheKind,
    plan_cache_from_config,
)
from techai_webutils.clients.model_gateway.routed.settings import PlanCacheSettings
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.cache import Cache
from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
from techai_webutils.core.types.routing import (
    ContextStrategy,
    ConversationHintKey,
    PlanCacheKey,
    ReasoningLevel,
    RouteRequirements,
    StickyPlan,
    requirements_hash,
)

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.routing import RoutePlanCache

_TTL_S = 60
"""The TTL the redis kind is configured with in these tests."""


def _key(
    *, task_class: str = "synthesis", streaming: bool = False, version: int = 3
) -> PlanCacheKey:
    """Return a plan-cache key for one fixed conversation.

    Args:
        task_class: The route the call was classified into.
        streaming: Whether the call streams (hashed into the key).
        version: The routing policy's version.

    Returns:
        The key.

    """
    return PlanCacheKey(
        org_id="org-1",
        workspace_id="ws-1",
        conversation_id="conv-1",
        task_class=task_class,
        requirements_hash=requirements_hash(RouteRequirements(streaming=streaming)),
        policy_version=version,
    )


_PLAN = StickyPlan(
    route="synthesis",
    endpoints=("anthropic/sonnet@primary", "anthropic/haiku@primary"),
    confidence=0.9,
    decider="overlord",
    reasoning_level=ReasoningLevel.HIGH,
    context_strategy=ContextStrategy.TRIMMED,
    tools=("search",),
    max_cost_usd=Decimal("0.05"),
    max_latency_ms=4000,
)
"""A plan with every directive set, so a round trip proves each one survives."""


@final
class _Rig:
    """A redis-kind plan cache over a mocked ``Cache`` and a mocked counter."""

    def __init__(self) -> None:
        """Build the mocks and the redis-kind plan cache over them."""
        cache = cast("MagicMock", create_autospec(Cache, instance=True))
        self.get: AsyncMock = cast("AsyncMock", cache.get)
        self.set: AsyncMock = cast("AsyncMock", cache.set)
        counter = cast("MagicMock", create_autospec(MetricCounter, instance=True))
        self.inc: MagicMock = cast("MagicMock", counter.inc)
        metrics = cast("MagicMock", create_autospec(MetricsProvider, instance=True))
        cast("MagicMock", metrics.counter).return_value = counter
        self.plan_cache: RoutePlanCache = plan_cache_from_config(
            PlanCacheSettings(kind=PlanCacheKind.REDIS, ttl_s=_TTL_S),
            cache=cast("Cache", cache),
            metrics=cast("MetricsProvider", metrics),
        )


def test_plan_cache_kind_unknown_raises() -> None:
    """Test that an unknown plan-cache kind fails the boot.

    **Why this test is important:**
      - A misspelled kind must not silently fall back to ``noop`` and turn stickiness
        off without anyone noticing.

    **What it tests:**
      - ``plan_cache_from_config`` raises ``INVALID_INPUT`` for an unknown kind
      - and for the ``redis`` kind with no ``Cache`` to store through

    """
    with pytest.raises(AppError) as unknown:
        _ = plan_cache_from_config(PlanCacheSettings(kind="memcached"))
    with pytest.raises(AppError) as no_cache:
        _ = plan_cache_from_config(PlanCacheSettings(kind=PlanCacheKind.REDIS))

    assert unknown.value.code == ErrorCode.INVALID_INPUT
    assert no_cache.value.code == ErrorCode.INVALID_INPUT


@pytest.mark.asyncio
async def test_noop_plan_cache_keeps_nothing() -> None:
    """Test that the default ``noop`` kind never returns a plan.

    **Why this test is important:**
      - ``noop`` is the default and the rollback switch: with it every call plans
        afresh, exactly as before stickiness existed.

    **What it tests:**
      - a ``put`` followed by a ``get`` on the default kind misses
      - ``invalidate`` is accepted

    """
    plan_cache = plan_cache_from_config(PlanCacheSettings())

    await plan_cache.put(_key(), _PLAN)
    await plan_cache.invalidate("org-1")

    assert await plan_cache.get(_key()) is None


def test_cache_key_changes_on_class_requirements_or_policy_version() -> None:
    """Test that a change to the task class, the call's needs or the policy re-plans.

    **Why this test is important:**
      - A sticky plan made for one class, one set of needs or one policy must never
        serve a call that differs in any of them: a policy change in particular may
        have removed the planned model.

    **What it tests:**
      - the rendered key differs when the class, the streaming need or the policy
        version changes, and is stable otherwise
      - it carries the ``routed:plan:`` prefix and its org as the invalidation scope
      - a conversation hint key renders under its own ``overlord:hint:`` prefix

    """
    base = _key().render()

    assert base == _key().render()
    assert base.startswith("routed:plan:org-1:ws-1:conv-1:")
    assert _key(task_class="lookup").render() != base
    assert _key(streaming=True).render() != base
    assert _key(version=4).render() != base
    assert _key().scope == "org-1"
    hint = ConversationHintKey(org_id="org-1", conversation_id="conv-1")
    assert hint.render() == "overlord:hint:org-1:conv-1"
    assert hint.scope == "org-1"


def test_sticky_plan_round_trips_and_rejects_a_malformed_document() -> None:
    """Test that a sticky plan survives its JSON form and a corrupt one is refused.

    **Why this test is important:**
      - The plan crosses Redis as JSON; a directive that does not survive (a ``Decimal``
        cap, the tools list) would change how a sticky turn is served.

    **What it tests:**
      - ``from_json(to_json(plan))`` equals the plan, every directive included
      - a document missing a field raises ``INVALID_INPUT``

    """
    assert StickyPlan.from_json(_PLAN.to_json()) == _PLAN
    with pytest.raises(AppError) as excinfo:
        _ = StickyPlan.from_json(b'{"route": "synthesis"}')
    assert excinfo.value.code == ErrorCode.INVALID_INPUT


@pytest.mark.asyncio
async def test_redis_plan_cache_folds_the_generation_into_the_key() -> None:
    """Test that the redis kind stores under the org's generation with the TTL.

    **Why this test is important:**
      - Invalidation works by moving the generation, so every read and write must go
        through it; a write that skipped it would survive an invalidation.

    **What it tests:**
      - ``put`` reads the generation and sets the plan JSON under the key plus that
        generation, with the configured TTL
      - ``get`` returns the stored plan
      - ``invalidate`` writes a new generation for the org

    """
    rig = _Rig()
    rig.get.side_effect = [b"g7", b"g7", _PLAN.to_json()]

    await rig.plan_cache.put(_key(), _PLAN)
    got = await rig.plan_cache.get(_key())
    await rig.plan_cache.invalidate("org-1")

    first = rig.set.await_args_list[0]
    assert first.args == (f"{_key().render()}#g7", _PLAN.to_json())
    assert first.kwargs == {"ttl_seconds": _TTL_S}
    assert got == _PLAN
    generation = rig.set.await_args_list[1]
    assert generation.args[0] == "routed:plangen:org-1"
    assert generation.args[1] != b"g7"


@pytest.mark.asyncio
async def test_redis_errors_degrade_to_a_miss_and_count() -> None:
    """Test that a Redis failure or a corrupt entry is a miss, never an error.

    **Why this test is important:**
      - Stickiness is an optimisation: an outage of its store must leave every call
        planned afresh, not failed.

    **What it tests:**
      - a ``get`` whose ``Cache`` raises returns ``None``
      - a corrupt stored plan returns ``None``
      - a ``put`` whose ``Cache`` raises is swallowed
      - each is counted ``result=error``

    """
    rig = _Rig()
    rig.get.side_effect = [OSError("down"), b"g1", b"not json", OSError("down")]

    assert await rig.plan_cache.get(_key()) is None
    assert await rig.plan_cache.get(_key()) is None
    await rig.plan_cache.put(_key(), _PLAN)

    assert rig.inc.call_count == len(("get", "corrupt", "put"))
    rig.inc.assert_called_with(result="error")
