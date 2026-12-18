"""Unit tests for the routing-policy commit: loader → store → decision → usage stream."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from techai_webutils.clients.decorators.token_accounting import (
    TokenAccountingOptions,
    TokenAccountingProxy,
)
from techai_webutils.clients.llm.stub import StubLlmProvider
from techai_webutils.clients.model_gateway import (
    GatewayConfig,
    GatewayKind,
    RoutedConfig,
    new_model_gateway_from_config,
)
from techai_webutils.clients.model_gateway.builder import ModelGatewayDependencies
from techai_webutils.clients.model_gateway.routed.policy_store import (
    routing_policy_store_from_config,
)
from techai_webutils.clients.model_gateway.routed.refreshing_policy_store import (
    PolicySnapshot,
    RefreshingPolicyStore,
)
from techai_webutils.clients.model_gateway.routed.shadow import ShadowRouter
from techai_webutils.clients.token_ledger.redis.entry import stream_entry
from techai_webutils.core.interfaces.llm import LLMMessage, LLMProvider
from techai_webutils.core.interfaces.model_gateway import (
    ModelGateway,
    RouteContext,
    RouteDecision,
    current_route_decision,
)
from techai_webutils.core.interfaces.routing import RoutePlanner
from techai_webutils.core.interfaces.token_ledger import (
    BudgetDecision,
    RouteRecord,
    TokenLedger,
    UsageRecord,
    UsageScope,
)
from techai_webutils.core.types.routing import Plan, PlanInput, RoutingPolicy
from techai_webutils.foundation.tokens.cost import PriceTable
from techai_webutils.foundation.tokens.policy import BudgetPolicy

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.routing import RoutingPolicyStore

_MESSAGES = [LLMMessage(role="user", content="what is the refund window")]
_COMMIT = "c0ffee01"
"""The commit the fixture loader stores the workspace policy at."""
_TENANT_COMMIT = "7e4a17"
"""The commit the fixture loader stores the tenant-wide policy at."""
_STREAM_KEY = "route_policy_commit"
"""The usage stream field the commit is written to (a consumer parses it by name)."""
_HAIKU = "anthropic/haiku"
"""The catalog id the stored policies pin ``generate`` to."""


def _stored_snapshot() -> PolicySnapshot:
    """Return a snapshot pinning ``generate`` to Haiku for org-1, with commits.

    Returns:
        A workspace policy for ``(org-1, ws-a)`` and a tenant-wide one for org-1, each
        with its commit.

    """
    pinned = RoutingPolicy(pins={"generate": _HAIKU})
    return PolicySnapshot(
        policies={("org-1", "ws-a"): pinned, ("org-1", ""): pinned},
        commits={("org-1", "ws-a"): _COMMIT, ("org-1", ""): _TENANT_COMMIT},
    )


async def _refreshed_store() -> RefreshingPolicyStore:
    """Return a refreshing store loaded once from ``_stored_snapshot``.

    Returns:
        The store, refreshed.

    """
    store = RefreshingPolicyStore(
        AsyncMock(return_value=_stored_snapshot()),
        fallback=routing_policy_store_from_config({}),
        interval_s=30,
    )
    await store.refresh()
    return store


def _gateway(
    catalog_raw: dict[str, object],
    routes_raw: dict[str, object],
    ctx: RouteContext,
    store: RoutingPolicyStore | None,
) -> ModelGateway:
    """Build a routed gateway whose context is always ``ctx``, over ``store``.

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).
        ctx: The routing context.
        store: The injected policy store; ``None`` keeps the configured one, which
            pins ``generate`` to Haiku for org-1.

    Returns:
        The routed gateway.

    """
    config = GatewayConfig(
        kind=GatewayKind.ROUTED,
        routed=RoutedConfig(
            catalog=catalog_raw,
            routes=routes_raw,
            policy_store={
                "kind": "config",
                "policies": {"org-1": {"pins": {"generate": _HAIKU}}},
            },
        ),
    )
    return new_model_gateway_from_config(
        config,
        options=ModelGatewayDependencies(
            provider_factory=lambda llm: StubLlmProvider(llm.model),
            context_provider=lambda: ctx,
            policy_store=store,
        ),
    )


def _served_decision() -> RouteDecision:
    """Return the route decision the last call left.

    Returns:
        The decision (the call ran, so there is one).

    """
    decision = current_route_decision()
    assert decision is not None
    return decision


def test_route_decision_and_record_default_to_no_policy_commit() -> None:
    """Test that a decision and a record carry no commit unless one is given.

    **Why this test is important:**
      - Every existing builder of ``RouteDecision`` and ``RouteRecord`` omits the new
        field; a default other than empty would stamp a commit no policy was stored at.

    **What it tests:**
      - both default ``policy_commit`` to ``""``, and both take one when given
    """
    assert not RouteDecision().policy_commit
    assert not RouteRecord().policy_commit
    assert RouteDecision(policy_commit=_COMMIT).policy_commit == _COMMIT
    assert RouteRecord(policy_commit=_COMMIT).policy_commit == _COMMIT


@pytest.mark.asyncio
async def test_gateway_records_the_policy_commit_of_a_stored_policy(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a call routed under a stored policy names that policy's commit.

    **Why this test is important:**
      - An operator rolling a routing policy back must see which version each call was
        planned under; the gateway is the only place that knows which entry answered.

    **What it tests:**
      - a call for ``(org-1, ws-a)`` is served by the stored pin and its decision's
        ``policy_commit`` is the workspace entry's commit
      - a call for another workspace of org-1 names the tenant-wide entry's commit

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    store = await _refreshed_store()
    workspace = RouteContext(tenant_id="org-1", workspace_id="ws-a", step="generate")
    tenant_wide = RouteContext(tenant_id="org-1", workspace_id="ws-b", step="generate")

    response = await _gateway(catalog_raw, routes_raw, workspace, store).complete(
        _MESSAGES
    )
    assert response.model == "haiku-use1"
    assert _served_decision().policy_commit == _COMMIT

    _ = await _gateway(catalog_raw, routes_raw, tenant_wide, store).complete(_MESSAGES)
    assert _served_decision().policy_commit == _TENANT_COMMIT


@pytest.mark.asyncio
async def test_gateway_records_no_commit_for_a_config_policy(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a policy from configuration names no commit.

    **Why this test is important:**
      - A configured policy was never stored, so naming a commit for it would point an
        operator at a version that does not exist.

    **What it tests:**
      - with the configured store (no injected one) the pin applies and the decision's
        ``policy_commit`` is empty
      - with a refreshing store whose snapshot has no entry for the tenant (its
        fallback answers), the commit is empty too

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    ctx = RouteContext(tenant_id="org-1", workspace_id="ws-a", step="generate")
    other = RouteContext(tenant_id="org-9", workspace_id="ws-a", step="generate")

    response = await _gateway(catalog_raw, routes_raw, ctx, None).complete(_MESSAGES)
    assert response.model == "haiku-use1"
    assert not _served_decision().policy_commit

    store = await _refreshed_store()
    _ = await _gateway(catalog_raw, routes_raw, other, store).complete(_MESSAGES)
    assert not _served_decision().policy_commit


def test_stream_entry_writes_the_route_policy_commit_key() -> None:
    """Test the usage stream field that carries the commit.

    **Why this test is important:**
      - The stream is a contract: a consumer reads the commit by this exact field name,
        and an empty value must not write a field it would parse as a commit.

    **What it tests:**
      - a route with a commit writes ``route_policy_commit`` with it
      - a route without one writes no such field
    """
    usage = UsageRecord(
        scope=UsageScope(org_id="org-1"),
        model="haiku",
        operation="llm_complete",
        input_tokens=1,
        output_tokens=1,
        ts=datetime(2026, 12, 1, tzinfo=UTC),
        route=RouteRecord(decider="local", policy_commit=_COMMIT),
    )

    assert stream_entry(usage)[_STREAM_KEY] == _COMMIT
    bare = UsageRecord(
        scope=usage.scope,
        model=usage.model,
        operation=usage.operation,
        input_tokens=1,
        output_tokens=1,
        ts=usage.ts,
        route=RouteRecord(decider="local"),
    )
    assert _STREAM_KEY not in stream_entry(bare)


@pytest.mark.asyncio
async def test_policy_commit_travels_from_loader_to_stream_entry(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test the whole hop: loader, store, gateway, token accounting, stream entry.

    **Why this test is important:**
      - Each hop drops the commit silently if it forgets to copy it; only the chain end
        to end shows that the commit a loader returns reaches the usage stream.

    **What it tests:**
      - a loader returning a ``PolicySnapshot``, the real refreshing store, the routed
        gateway, the token-accounting proxy and ``stream_entry``: the recorded usage's
        route carries the commit, and its stream entry writes it under
        ``route_policy_commit``

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    ctx = RouteContext(tenant_id="org-1", workspace_id="ws-a", step="generate")
    gateway = _gateway(catalog_raw, routes_raw, ctx, await _refreshed_store())
    ledger = MagicMock(spec=TokenLedger)
    ledger.check_budget = AsyncMock(
        return_value=BudgetDecision(
            allowed=True,
            reason="within_budget",
            remaining_tokens=None,
            remaining_cost_usd=Decimal(0),
        )
    )
    ledger.record = AsyncMock()
    proxy = TokenAccountingProxy(
        gateway,
        options=TokenAccountingOptions(
            ledger=ledger,
            scope=lambda: UsageScope(org_id="org-1", workspace_id="ws-a"),
            prices=PriceTable(prices={}, version="v0"),
            policy=BudgetPolicy(),
            step="generate",
        ),
    )

    _ = await cast("LLMProvider", cast("object", proxy)).complete(_MESSAGES)

    usage = cast(
        "UsageRecord",
        cast("MagicMock", cast("AsyncMock", ledger.record).await_args).args[0],
    )
    assert usage.route is not None
    assert usage.route.policy_commit == _COMMIT
    assert stream_entry(usage)[_STREAM_KEY] == _COMMIT


@pytest.mark.asyncio
async def test_shadow_decision_carries_the_live_policy_commit() -> None:
    """Test that a shadow decision names the policy commit of the live call it shadows.

    **Why this test is important:**
      - A shadow plan runs under the same policy as its live call; without the commit an
        analysis comparing shadows across a policy rollback could not tell the versions
        apart. The shadow builds its own decision, so it inherits nothing by accident.

    **What it tests:**
      - the decision the shadow records carries the live decision's ``policy_commit``
    """
    planner = MagicMock(spec=RoutePlanner)
    planner.plan = AsyncMock(return_value=MagicMock(spec=Plan))
    record = MagicMock()
    shadow = ShadowRouter(
        planner,
        lambda _plan, _rejections: RouteDecision(model_id=_HAIKU, shadow=True),
        record,
    )

    shadow.submit(
        RouteContext(tenant_id="org-1", step="generate"),
        MagicMock(spec=PlanInput),
        {},
        RouteDecision(model_id=_HAIKU, policy_commit=_COMMIT),
    )
    await shadow.drain()

    recorded = cast("RouteDecision", record.call_args.args[0])
    assert (recorded.shadow, recorded.policy_commit) == (True, _COMMIT)
