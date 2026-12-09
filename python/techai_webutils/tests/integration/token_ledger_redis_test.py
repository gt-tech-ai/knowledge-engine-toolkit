"""Integration tests for ``RedisTokenLedger`` against a real Redis 7 (testcontainers).

The unit suite mocks the client; this suite proves what only a real server can: the Lua
script's atomic counters and expiry, the stream entry the durable ledger drains, and
``MAXLEN ~`` trimming.
"""

from __future__ import annotations

from datetime import UTC, datetime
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
    RouteRecord,
    UsageRecord,
    UsageScope,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

_EXPECTED_MONTH = 12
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
async def test_counter_increments_and_expires_at_window(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test that recorded usage accumulates in the window hash.

    The hash expires at the month's end.

    **Why this test is important:**
      - Budgets are checked against these counters; they must sum exactly and roll over at
        the window boundary, or an org is blocked forever or never.

    **What it tests:**
      - two records sum to exactly ``{input 300, output 40, embed 0, cost 21600
        micro-dollars}``
      - the hash's absolute expiry (``EXPIRETIME``) is the first instant of next UTC month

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

    key = f"{prefix}:org-1:w-1:{now.strftime('%Y-%m')}"
    next_month = datetime(
        now.year + (now.month == _EXPECTED_MONTH), now.month % 12 + 1, 1, tzinfo=UTC
    )
    assert await redis_client.hgetall(key) == {
        "input_tokens": "300",
        "output_tokens": "40",
        "embed_tokens": "0",
        "cost_micro_usd": "21600",
    }
    assert await redis_client.expiretime(key) == int(next_month.timestamp())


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
async def test_check_budget_reads_the_stored_enforcement(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test that a limits hash written by the budget owner reports its enforcement.

    **Why this test is important:**
      - The owner writes ``enforcement`` beside ``tokens`` with a real ``HSET``; the hot
        path must decode it from a real Redis reply (strings, not bytes, with
        ``decode_responses``), or ``per_budget`` enforcement never sees an admin's level.

    **What it tests:**
      - after ``HSET limits tokens 100 enforcement hard`` and 120 recorded tokens,
        ``check_budget`` is exhausted with ``Enforcement.HARD``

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
    scope = _record(datetime.now(UTC)).scope
    _ = await redis_client.hset(
        f"{prefix}:limits:org-1:w-1", mapping={"tokens": "100", "enforcement": "hard"}
    )
    await ledger.record(_record(datetime.now(UTC)))

    decision = await ledger.check_budget(scope)

    assert (decision.allowed, decision.enforcement) == (False, Enforcement.HARD)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_route_and_refusal_entries_carry_their_fields(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test the optional stream fields: a routed call's route, and a refusal.

    **Why this test is important:**
      - aiops shows each call's route and the latest enforcement event from these
        entries; a refusal that wrote a counter would also eat the budget it reports.

    **What it tests:**
      - a record with a route appends ``route_*`` and ``pricing_model`` fields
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
        route=RouteRecord(
            decider="overlord",
            reason="classified",
            confidence=0.5,
            escalated=True,
            task_class="synthesis",
            served_model="anthropic/haiku",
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
        k: v for k, v in first.items() if k.startswith("route_") or k == "pricing_model"
    } == {
        "pricing_model": "anthropic/haiku",
        "route_decider": "overlord",
        "route_reason": "classified",
        "route_confidence": "0.5",
        "route_escalated": "1",
        "route_task_class": "synthesis",
        "route_served_model": "anthropic/haiku",
    }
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
