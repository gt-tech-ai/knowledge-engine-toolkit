"""Integration tests for ``RedisTokenLedger`` against a real Redis 7 (testcontainers).

The unit suite mocks the client; this suite proves what only a real server can: the Lua
script's atomic counters and expiry, the stream entry the durable ledger drains, and
``MAXLEN ~`` trimming.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, cast

import pytest
import pytest_asyncio
from redis.asyncio import Redis

from techai_webutils.clients.token_ledger import (
    TokenLedgerConfig,
    TokenLedgerKind,
    token_ledger_from_config,
)
from techai_webutils.core.interfaces.token_ledger import (
    Enforcement,
    Period,
    RouteRecord,
    UsageRecord,
    UsageScope,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

_EXPIRY_DAYS = 33
_EXPECTED_LENGTH = 100
_EXPECTED_LENGTH_200 = 200


@pytest_asyncio.fixture
async def redis_client(redis_container: object) -> AsyncIterator[Redis]:
    """Yield a ``decode_responses`` async client bound to the session's Redis container.

    Args:
        redis_container: A real Redis server for the session.

    Yields:
        A ``decode_responses`` async client bound.

    """
    host = redis_container.get_container_host_ip()
    port = int(redis_container.get_exposed_port(redis_container.port))
    client = Redis(host=host, port=port, decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


def _record(
    ts: datetime, *, input_tokens: int = 100, output_tokens: int = 20
) -> UsageRecord:
    """One generation for org-1 / w-1 at ``ts``.

    Args:
        ts: When the call happened.
        input_tokens: The prompt's tokens.
        output_tokens: The answer's tokens.

    Returns:
        The usage record.

    """
    return UsageRecord(
        scope=UsageScope(
            org_id="org-1", team_id="t-1", workspace_id="w-1", user_id="u-1"
        ),
        model="nova-lite",
        operation="llm_stream",
        step="generate",
        latency_ms=12,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=Decimal("0.010800"),
        pricing_version="2026-10",
        trace_id="4bf92f3577b34da6a3ce929d0e0e4736",
        ts=ts,
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_counters_increment_per_scope_node_and_expire_after_the_day(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test that recorded usage accumulates in one daily hash per scope node.

    Each hash expires 32 days after its day ends.

    **Why this test is important:**
      - Budgets at every level are checked against these counters; they must sum exactly
        for each node and expire, or a limit under-counts or the keys pile up.

    **What it tests:**
      - two records sum to exactly ``{input 300, output 40, embed 0, cost 21600
        micro-dollars}`` in each of the org, team, workspace and user day hashes, the
        cost under ``cost_micro_usd:list`` (the records name no basis) and the
        deprecated all-basis ``cost_micro_usd``
      - each hash's absolute expiry (``EXPIRETIME``) is 33 days after the day's start

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.

    """
    prefix = f"tl-{request.node.name}"
    ledger = token_ledger_from_config(
        TokenLedgerConfig(
            kind=TokenLedgerKind.REDIS, redis_prefix=prefix, stream=f"{prefix}:usage"
        ),
        redis=redis_client,
    )
    now = datetime.now(UTC)

    await ledger.record(_record(now))
    await ledger.record(_record(now, input_tokens=200, output_tokens=20))

    day_start = datetime(now.year, now.month, now.day, tzinfo=UTC)
    for node in ("org:-", "team:t-1", "workspace:w-1", "user:u-1"):
        key = f"{prefix}:c:org-1:{node}:{now.date().isoformat()}"
        assert await redis_client.hgetall(key) == {
            "input_tokens": "300",
            "output_tokens": "40",
            "embed_tokens": "0",
            "cost_micro_usd": "21600",
            "cost_micro_usd:list": "21600",
        }, node
        assert await redis_client.expiretime(key) == int(
            (day_start + timedelta(days=_EXPIRY_DAYS)).timestamp()
        ), node


@pytest.mark.integration
@pytest.mark.asyncio
async def test_xadd_entry_reads_back_with_contract_fields(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Each record appends one stream entry carrying exactly the contract.

    Fields.

    **Why this test is important:**
      - The durable ledger's drainer parses these entries; a missing or renamed field
        loses usage.

    **What it tests:**
      - one ``XADD`` per record, whose fields equal the contract mapping value-for-value:
        the call kind (``operation``), the ``step`` and the ``latency_ms`` among them

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.

    """
    prefix = f"tl-{request.node.name}"
    stream = f"{prefix}:usage"
    ledger = token_ledger_from_config(
        TokenLedgerConfig(kind=TokenLedgerKind.REDIS, redis_prefix=prefix, stream=stream),
        redis=redis_client,
    )
    ts = datetime.now(UTC).replace(microsecond=0)

    await ledger.record(_record(ts))

    entries = await redis_client.xrange(stream)
    assert entries is not None
    assert len(entries) == 1
    assert entries[0][1] == {
        "org_id": "org-1",
        "team_id": "t-1",
        "workspace_id": "w-1",
        "user_id": "u-1",
        "model": "nova-lite",
        "operation": "llm_stream",
        "input_tokens": "100",
        "output_tokens": "20",
        "embed_tokens": "0",
        "cost_usd": "0.010800",
        "pricing_version": "2026-10",
        "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
        "step": "generate",
        "latency_ms": "12",
        "cache_hit": "0",
        "ts": ts.isoformat().replace("+00:00", "Z"),
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stream_is_trimmed_to_maxlen(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test that the usage stream stays bounded by the approximate ``MAXLEN``.

    **Why this test is important:**
      - If the drainer stalls, an unbounded stream would grow until Redis runs out of
        memory.

    **What it tests:**
      - after 1000 records with ``stream_maxlen=100`` the stream holds at most 100 entries
        plus one radix-tree node (Redis trims ``~`` at node granularity; default 100
        entries per node)

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.

    """
    prefix = f"tl-{request.node.name}"
    stream = f"{prefix}:usage"
    ledger = token_ledger_from_config(
        TokenLedgerConfig(
            kind=TokenLedgerKind.REDIS,
            redis_prefix=prefix,
            stream=stream,
            stream_maxlen=100,
        ),
        redis=redis_client,
    )
    now = datetime.now(UTC)

    for _ in range(1000):
        await ledger.record(_record(now))

    length = await redis_client.xlen(stream)
    assert _EXPECTED_LENGTH <= length <= _EXPECTED_LENGTH_200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_route_and_refusal_entries_carry_their_fields(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test the optional stream fields: a routed call's route, and a refusal.

    **Why this test is important:**
      - A consumer shows each call's route and the latest enforcement event from these
        entries; a refusal that wrote a counter would also eat the budget it reports.

    **What it tests:**
      - a record with a route appends ``route_*`` (the policy commit included),
        ``pricing_model`` and ``price_basis`` fields; a record without a basis writes no
        ``price_basis`` field
      - ``record_refusal`` appends one zero-token ``operation=refusal`` entry with the
        step, reason and binding, and leaves no counter hash behind

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.

    """
    prefix = f"tl-{request.node.name}"
    stream = f"{prefix}:usage"
    ledger = token_ledger_from_config(
        TokenLedgerConfig(kind=TokenLedgerKind.REDIS, redis_prefix=prefix, stream=stream),
        redis=redis_client,
    )
    ts = datetime.now(UTC).replace(microsecond=0)
    routed = UsageRecord(
        scope=UsageScope(org_id="org-1", workspace_id="w-1"),
        model="qwen",
        operation="llm_complete",
        step="generate",
        input_tokens=1,
        output_tokens=1,
        ts=ts,
        pricing_model="anthropic/haiku",
        price_basis="shadow",
        route=RouteRecord(
            decider="overlord",
            reason="classified",
            confidence=0.5,
            escalated=True,
            task_class="synthesis",
            served_model="anthropic/haiku",
            policy_commit="c0ffee",
        ),
    )

    await ledger.record(routed)
    _ = await redis_client.delete(f"{prefix}:org-1:w-1:{ts:%Y-%m}")
    await ledger.record_refusal(
        UsageScope(org_id="org-1", workspace_id="w-1"),
        "generate",
        "budget_exhausted",
        "workspace:w-1:monthly",
    )

    entries = await redis_client.xrange(stream)
    assert entries is not None
    first, refusal = (cast("dict[str, str]", fields) for _, fields in entries)
    assert {
        k: v
        for k, v in first.items()
        if k.startswith("route_") or k in {"pricing_model", "price_basis"}
    } == {
        "pricing_model": "anthropic/haiku",
        "price_basis": "shadow",
        "route_decider": "overlord",
        "route_reason": "classified",
        "route_confidence": "0.5",
        "route_escalated": "1",
        "route_task_class": "synthesis",
        "route_policy_commit": "c0ffee",
        "route_served_model": "anthropic/haiku",
    }
    assert "price_basis" not in refusal
    assert (refusal["operation"], refusal["step"], refusal["model"]) == (
        "refusal",
        "generate",
        "none",
    )
    assert (refusal["reason"], refusal["binding"]) == (
        "budget_exhausted",
        "workspace:w-1:monthly",
    )
    assert (refusal["input_tokens"], refusal["cost_usd"]) == ("0", "0")
    assert await redis_client.keys(f"{prefix}:org-1:*") == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_marker_field_without_its_limits_hash_is_stale_on_a_real_redis(
    redis_client: Redis,
) -> None:
    """Test the stale-limits marker contract against a real server, at the default prefix.

    **Why this test is important:**
      - The marker is a contract with the limits' owner, who writes it in Redis under a
        literal key and field; only a real server proves the ledger reads exactly that,
        in the same pipeline as the limits, and that a key spelled differently is inert.

    **What it tests:**
      - the hash ``token_ledger:m:org1`` with field ``team:t1:monthly`` = ``hard`` and no
        limits hash refuses the team's call: ``limits_stale``, binding
        ``team:t1:monthly``, enforcement ``hard``
      - once the limits hash ``token_ledger:l:org1:team:t1:monthly`` exists, the same
        call is judged by it (``within_budget``)
      - an org with no marker is ``no_limit``, and stays so when the same field sits
        under a near-miss key: a cluster hash tag (``token_ledger:m:{org1}``) or another
        org's marker (``token_ledger:m:org2``)

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.

    """
    ledger = token_ledger_from_config(
        TokenLedgerConfig(kind=TokenLedgerKind.REDIS), redis=redis_client
    )
    scope = UsageScope(org_id="org1", team_id="t1")
    marker, limits = "token_ledger:m:org1", "token_ledger:l:org1:team:t1:monthly"
    near_misses = ("token_ledger:m:{org1}", "token_ledger:m:org2")
    try:
        for key in near_misses:
            _ = await redis_client.hset(key, "team:t1:monthly", "hard")
        none = await ledger.check_budget(scope)
        _ = await redis_client.hset(marker, "team:t1:monthly", "hard")
        stale = await ledger.check_budget(scope)
        _ = await redis_client.hset(limits, mapping={"tokens": "1000"})
        fresh = await ledger.check_budget(scope)
    finally:
        _ = await redis_client.delete(marker, limits, *near_misses)

    assert (none.allowed, none.reason) == (True, "no_limit")
    assert (stale.allowed, stale.reason, stale.binding, stale.enforcement) == (
        False,
        "limits_stale",
        "team:t1:monthly",
        Enforcement.HARD,
    )
    assert (fresh.allowed, fresh.reason) == (True, "within_budget")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_ceiling_caps_a_refusal_across_every_team(redis_client: Redis) -> None:
    """Test the ceiling hash contract against a real server, at the default prefix.

    **Why this test is important:**
      - The ceiling is written by the settings owner under a literal key and field; only
        a real server proves the ledger reads it, in the limits pipeline, for every team
        the caller belongs to and not only the one charged.

    **What it tests:**
      - an exhausted hard org budget refuses with enforcement ``hard`` while no ceiling
        is stored
      - with ``token_ledger:p:org1:team:t2`` field ``ceiling`` = ``shadow`` (a team the
        caller belongs to but is not charged to), the same call refuses with enforcement
        ``shadow`` and the same binding
      - the org's own ``soft`` ceiling beside it leaves ``shadow``, the strictest

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.

    """
    ledger = token_ledger_from_config(
        TokenLedgerConfig(kind=TokenLedgerKind.REDIS), redis=redis_client
    )
    scope = UsageScope(org_id="org1", team_id="t1", team_ids=("t1", "t2"))
    limits = "token_ledger:l:org1:org:-:monthly"
    team, org = "token_ledger:p:org1:team:t2", "token_ledger:p:org1:org:-"
    try:
        _ = await redis_client.hset(
            limits, mapping={"tokens": "0", "enforcement": "hard"}
        )
        before = await ledger.check_budget(scope)
        _ = await redis_client.hset(team, "ceiling", "shadow")
        shadow = await ledger.check_budget(scope)
        _ = await redis_client.hset(org, "ceiling", "soft")
        both = await ledger.check_budget(scope)
    finally:
        _ = await redis_client.delete(limits, team, org)

    assert (before.allowed, before.binding, before.enforcement) == (
        False,
        "org:-:monthly",
        Enforcement.HARD,
    )
    assert (shadow.binding, shadow.enforcement) == ("org:-:monthly", Enforcement.SHADOW)
    assert both.enforcement == Enforcement.SHADOW


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_team_of_another_org_caps_nothing(redis_client: Redis) -> None:
    """Test that a ceiling stored under another organization never reaches a scope.

    **Why this test is important:**
      - ``team_ids`` only ever loosens enforcement; if a team id could name a ceiling
        outside the caller's organization, one tenant's ``shadow`` would serve another
        tenant's exhausted budget.

    **What it tests:**
      - with ``token_ledger:p:org2:team:t2`` field ``ceiling`` = ``shadow``, a caller of
        ``org1`` listing team ``t2`` over an exhausted hard org budget still refuses at
        ``hard``, and the decision carries no ceiling

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.

    """
    ledger = token_ledger_from_config(
        TokenLedgerConfig(kind=TokenLedgerKind.REDIS), redis=redis_client
    )
    scope = UsageScope(org_id="org1", team_id="t1", team_ids=("t1", "t2"))
    limits = "token_ledger:l:org1:org:-:monthly"
    foreign = "token_ledger:p:org2:team:t2"
    try:
        _ = await redis_client.hset(
            limits, mapping={"tokens": "0", "enforcement": "hard"}
        )
        _ = await redis_client.hset(foreign, "ceiling", "shadow")
        decision = await ledger.check_budget(scope)
    finally:
        _ = await redis_client.delete(limits, foreign)

    assert (decision.allowed, decision.enforcement, decision.ceiling) == (
        False,
        Enforcement.HARD,
        None,
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cost_is_counted_per_basis_and_a_budget_meters_the_headline(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test the per-basis counters the record script writes and the budget reads.

    **Why this test is important:**
      - The script must add a call's cost to its own basis and to the total in the same
        atomic step, and a cost limit must meter billed spend alone when there is any,
        shadow spend otherwise, against the real server.

    **What it tests:**
      - a shadow-only day writes ``cost_micro_usd:shadow`` and the total, and a $0.02
        hard workspace limit is exhausted by 21,600 shadow micro-dollars
      - adding 10,800 list micro-dollars the same day writes ``cost_micro_usd:list``
        beside them (total 32,400), and the limit then meters only the list spend:
        allowed, $0.0092 left
      - a hash holding only the earlier total (an earlier writer's) reads as list spend
        in ``usage``, whose ``metered_cost_usd`` is the billed cost alone

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.

    """
    prefix = f"tl-{request.node.name}"
    ledger = token_ledger_from_config(
        TokenLedgerConfig(
            kind=TokenLedgerKind.REDIS, redis_prefix=prefix, stream=f"{prefix}:usage"
        ),
        redis=redis_client,
    )
    now = datetime.now(UTC)
    scope = UsageScope(org_id="org-1", team_id="t-1", workspace_id="w-1", user_id="u-1")
    key = f"{prefix}:c:org-1:workspace:w-1:{now.date().isoformat()}"
    _ = await redis_client.hset(
        f"{prefix}:l:org-1:workspace:w-1:daily",
        mapping={"cost_usd": "0.02", "enforcement": "hard"},
    )

    shadow = _record(now)
    await ledger.record(replace(shadow, price_basis="shadow"))
    await ledger.record(replace(shadow, price_basis="shadow"))
    shadow_only = await ledger.check_budget(scope)
    shadow_fields = await redis_client.hgetall(key)
    await ledger.record(replace(shadow, price_basis="list"))
    mixed = await ledger.check_budget(scope)
    mixed_fields = await redis_client.hgetall(key)
    legacy_key = f"{prefix}:c:org-1:user:u-9:{now.date().isoformat()}"
    _ = await redis_client.hset(legacy_key, mapping={"cost_micro_usd": "5000"})
    legacy = await ledger.usage(replace(scope, user_id="u-9"), Period.DAILY)

    assert (shadow_fields["cost_micro_usd"], shadow_fields["cost_micro_usd:shadow"]) == (
        "21600",
        "21600",
    )
    assert "cost_micro_usd:list" not in shadow_fields
    assert (shadow_only.allowed, shadow_only.binding) == (False, "workspace:w-1:daily")
    assert mixed_fields["cost_micro_usd"] == "32400"
    assert mixed_fields["cost_micro_usd:list"] == "10800"
    assert (mixed.allowed, mixed.remaining_cost_usd) == (True, Decimal("0.009200"))
    assert legacy.cost_by_basis["list"] == Decimal("0.005")
    assert legacy.metered_cost_usd == Decimal("0.005")
