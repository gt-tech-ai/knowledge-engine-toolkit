"""Integration tests: ``RedisTokenLedger`` enforces every scope node, period and quota.

A real Redis 7 (testcontainers) proves what a mocked client cannot: one atomic script
increments a daily counter per scope node, a limit at any node and period binds a call
from below it, the most restrictive limit decides and names itself, and the per-minute
request quota counts once per ``admit``.
"""

from __future__ import annotations

import statistics
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, cast

import pytest
import pytest_asyncio
from redis.asyncio import Redis

from techai_webutils.clients.token_ledger import TokenLedgerConfig, TokenLedgerKind
from techai_webutils.clients.token_ledger.redis import RedisTokenLedger
from techai_webutils.core.interfaces.token_ledger import (
    Enforcement,
    Period,
    UsageRecord,
    UsageScope,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from redis.typing import EncodableT, FieldT


Level = Literal["org", "team", "workspace", "user"]

_NOW = datetime(2026, 12, 9, 15, 30, 10, tzinfo=UTC)
_SCOPE = UsageScope(org_id="org-1", team_id="t-1", workspace_id="w-1", user_id="u-1")
_NODE_IDS: dict[Level, str] = {
    "org": "-",
    "team": "t-1",
    "workspace": "w-1",
    "user": "u-1",
}
_LEVELS: tuple[Level, ...] = ("org", "team", "workspace", "user")
_LIMIT = 100
_P99_BOUND_MS = 50.0
_RPM = 2


@pytest_asyncio.fixture
async def redis_client(redis_container: object) -> AsyncIterator[Redis]:
    """Yield a ``decode_responses`` async client bound to the session's Redis.

    Args:
        redis_container: A real Redis server for the session.

    Yields:
        A ``decode_responses`` async client.

    """
    host = redis_container.get_container_host_ip()
    port = int(redis_container.get_exposed_port(redis_container.port))
    client = Redis(host=host, port=port, decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


def _ledger(
    client: Redis, prefix: str, clock: Callable[[], datetime] = lambda: _NOW
) -> RedisTokenLedger:
    """Return a Redis ledger under ``prefix`` reading time from ``clock``.

    Args:
        client: The Redis client.
        prefix: The ledger's key prefix.
        clock: Supplies the current time.

    Returns:
        The ledger.

    """
    return RedisTokenLedger(
        client,
        TokenLedgerConfig(
            kind=TokenLedgerKind.REDIS, redis_prefix=prefix, stream=f"{prefix}:s"
        ),
        clock=clock,
    )


def _usage(tokens: int, *, ts: datetime = _NOW) -> UsageRecord:
    """Return ``tokens`` input tokens used by ``_SCOPE`` at ``ts``.

    Args:
        tokens: The tokens used.
        ts: When the call happened.

    Returns:
        The usage.

    """
    return UsageRecord(
        scope=_SCOPE,
        model="m",
        operation="llm_complete",
        step="generate",
        input_tokens=tokens,
        output_tokens=0,
        ts=ts,
    )


async def _limit(
    client: Redis,
    prefix: str,
    level: Level,
    period: Period,
    **fields: str,
) -> None:
    """Write the limits hash of ``level``'s node for ``period``.

    Args:
        client: The Redis client.
        prefix: The ledger's key prefix.
        level: The scope level the limit sits on.
        period: The period the limit covers.
        **fields: The hash fields (``tokens``, ``cost_usd``, ``enforcement``, …).

    """
    key = f"{prefix}:l:org-1:{level}:{_NODE_IDS[level]}:{period.value}"
    _ = await client.hset(key, mapping=cast("dict[FieldT, EncodableT]", fields))


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("period", list(Period))
@pytest.mark.parametrize("level", _LEVELS)
async def test_a_limit_at_any_node_and_period_refuses_after_spend(
    redis_client: Redis, request: pytest.FixtureRequest, level: Level, period: Period
) -> None:
    """Test that a limit at any scope node and period binds the call.

    **Why this test is important:**
      - The console creates budgets at every level and period; before this layout only
        the workspace counter of the configured window was ever read, so team, user,
        org-under-a-workspace and daily or rolling budgets never refused anything.

    **What it tests:**
      - for each of the 4 levels by 3 periods, a 100-token limit allows a call with
        nothing spent, then 120 tokens spent by a scope under that node refuse it with
        ``budget_exhausted``, the node and period named as the binding, and the limit's
        own enforcement reported

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.
        level: The scope level the limit sits on.
        period: The period the limit covers.

    """
    prefix = f"tl-{request.node.name}"
    ledger = _ledger(redis_client, prefix)
    await _limit(
        redis_client, prefix, level, period, tokens=str(_LIMIT), enforcement="hard"
    )

    before = await ledger.check_budget(_SCOPE)
    await ledger.record(_usage(_LIMIT + 20))
    after = await ledger.check_budget(_SCOPE)

    assert (before.allowed, before.reason) == (True, "within_budget")
    assert (after.allowed, after.reason) == (False, "budget_exhausted")
    assert after.binding == f"{level}:{_NODE_IDS[level]}:{period.value}"
    assert after.enforcement is Enforcement.HARD


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_most_restrictive_limit_decides_and_names_itself(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test that an exhausted org limit refuses while the workspace limit is fine.

    **Why this test is important:**
      - An org budget must cap every workspace under it; a per-call check of only the
        call's own workspace let an org overspend through its workspaces.

    **What it tests:**
      - org monthly 100 (spent 120) and workspace monthly 1000 → refused with binding
        ``org:-:monthly``
      - raising nothing else, an allowed call under two limits reports the tighter
        remaining tokens and names that limit

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.

    """
    prefix = f"tl-{request.node.name}"
    ledger = _ledger(redis_client, prefix)
    await _limit(redis_client, prefix, "org", Period.MONTHLY, tokens="100")
    await _limit(redis_client, prefix, "workspace", Period.MONTHLY, tokens="1000")

    await ledger.record(_usage(120))
    refused = await ledger.check_budget(_SCOPE)
    await _limit(redis_client, prefix, "org", Period.MONTHLY, tokens="500")
    allowed = await ledger.check_budget(_SCOPE)

    assert (refused.allowed, refused.binding) == (False, "org:-:monthly")
    assert (allowed.allowed, allowed.remaining_tokens, allowed.binding) == (
        True,
        380,
        "org:-:monthly",
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cost_limit_and_usage_snapshot_use_exact_arithmetic(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test that a dollar cap subtracts micro-dollar counters exactly, and ``usage`` sums.

    **Why this test is important:**
      - Cost budgets are the headline FinOps control; a rounding slip lets an org
        overspend or blocks it early, and the summary must agree with the counters.

    **What it tests:**
      - 100 input + 20 output + 5 embed tokens costing $0.0108 against a $0.05 / 1000
        token limit leaves 875 tokens and $0.0392
      - the same spend past a $0.01 cap is exhausted with ``remaining_cost_usd`` 0
      - ``usage`` for the scope's deepest node (the user) returns those totals

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.

    """
    prefix = f"tl-{request.node.name}"
    ledger = _ledger(redis_client, prefix)
    await _limit(
        redis_client,
        prefix,
        "workspace",
        Period.MONTHLY,
        tokens="1000",
        cost_usd="0.05",
    )
    spend = UsageRecord(
        scope=_SCOPE,
        model="m",
        operation="llm_complete",
        input_tokens=100,
        output_tokens=20,
        embed_tokens=5,
        cost_usd=Decimal("0.0108"),
        ts=_NOW,
    )

    await ledger.record(spend)
    within = await ledger.check_budget(_SCOPE)
    await _limit(redis_client, prefix, "workspace", Period.MONTHLY, cost_usd="0.01")
    _ = await redis_client.hdel(f"{prefix}:l:org-1:workspace:w-1:monthly", "tokens")
    exhausted = await ledger.check_budget(_SCOPE)
    summary = await ledger.usage(_SCOPE, Period.MONTHLY)

    assert (within.remaining_tokens, within.remaining_cost_usd) == (
        875,
        Decimal("0.039200"),
    )
    assert (exhausted.allowed, exhausted.remaining_cost_usd) == (False, Decimal(0))
    assert (
        summary.input_tokens,
        summary.output_tokens,
        summary.embed_tokens,
        summary.cost_usd,
    ) == (100, 20, 5, Decimal("0.010800"))


@pytest.mark.integration
@pytest.mark.asyncio
async def test_monthly_window_starts_on_the_reset_day(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test that a monthly budget with reset day 10 counts from the 10th.

    **Why this test is important:**
      - Finance months rarely start on the 1st; usage before the reset day must not
        count against this period, and the day itself must.

    **What it tests:**
      - with reset day 10 on 2026-12-12, usage on 12-09 is outside the window and usage
        on 12-10 is inside it
      - the same usage with reset day 1 is all inside

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.

    """
    prefix = f"tl-{request.node.name}"
    today = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    ledger = _ledger(redis_client, prefix, lambda: today)
    await _limit(
        redis_client, prefix, "workspace", Period.MONTHLY, tokens="1000", reset_day="10"
    )

    await ledger.record(_usage(300, ts=today - timedelta(days=3)))
    await ledger.record(_usage(200, ts=today - timedelta(days=2)))
    from_tenth = await ledger.check_budget(_SCOPE)
    await _limit(
        redis_client, prefix, "workspace", Period.MONTHLY, tokens="1000", reset_day="1"
    )
    from_first = await ledger.check_budget(_SCOPE)

    assert from_tenth.remaining_tokens == _LIMIT * 8
    assert from_first.remaining_tokens == _LIMIT * 5


@pytest.mark.integration
@pytest.mark.asyncio
async def test_request_quota_counts_once_per_admit_and_resets_each_minute(
    redis_client: Redis, request: pytest.FixtureRequest
) -> None:
    """Test the per-minute request quota of a scope node.

    **Why this test is important:**
      - Wireframe 02 sets a requests-per-minute quota per scope; it must count a query
        once, refuse the call over it, and give the allowance back the next minute.

    **What it tests:**
      - with ``rpm=2`` on the workspace, the third ``admit`` in a minute is refused:
        ``quota_exceeded``, binding ``workspace:w-1:rpm``, the limit's enforcement
      - the next minute allows again
      - a scope node with no ``rpm`` is allowed with reason ``no_limit`` and writes no
        rate key

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.

    """
    prefix = f"tl-{request.node.name}"
    now = {"t": _NOW}
    ledger = _ledger(redis_client, prefix, lambda: now["t"])
    unlimited = await ledger.admit(UsageScope(org_id="org-9"))
    await _limit(
        redis_client,
        prefix,
        "workspace",
        Period.MONTHLY,
        rpm=str(_RPM),
        enforcement="soft",
    )

    first = await ledger.admit(_SCOPE)
    second = await ledger.admit(_SCOPE)
    third = await ledger.admit(_SCOPE)
    now["t"] = _NOW + timedelta(minutes=1)
    next_minute = await ledger.admit(_SCOPE)

    assert (unlimited.allowed, unlimited.reason) == (True, "no_limit")
    assert [first.allowed, second.allowed, next_minute.allowed] == [True] * 3
    assert (third.allowed, third.reason, third.binding, third.enforcement) == (
        False,
        "quota_exceeded",
        "workspace:w-1:rpm",
        Enforcement.SOFT,
    )
    assert await redis_client.keys(f"{prefix}:r:org-9:*") == []


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("levels", "periods"),
    [
        (("org", "workspace"), (Period.MONTHLY,)),
        (_LEVELS, (Period.MONTHLY, Period.ROLLING_30D)),
    ],
    ids=["typical-org-and-workspace-monthly", "worst-case-4-nodes-monthly-and-rolling"],
)
async def test_check_budget_latency_stays_within_the_regression_bound(
    redis_client: Redis,
    request: pytest.FixtureRequest,
    levels: tuple[Level, ...],
    periods: tuple[Period, ...],
) -> None:
    """Measure ``check_budget`` for a typical and for the worst-case set of limits.

    **Why this test is important:**
      - The check runs before every model call; the layout trades a heavier read (up to
        31 daily counters per node) for correctness, and a regression in its cost would
        land on every query.

    **What it tests:**
      - 200 checks over 31 days of spend finish with a p99 under 50 ms (a regression
        bound, not a jitter assertion) for an org and workspace with a monthly limit
        and for four nodes with monthly and rolling limits; p50 and p99 are written to
        stdout for the ADR

    Args:
        redis_client: A ``decode_responses`` async client on the session's Redis.
        request: The test's pytest request.
        levels: The scope levels that carry limits.
        periods: The periods each of them limits.

    """
    prefix = f"tl-{request.node.name}"
    ledger = _ledger(redis_client, prefix)
    for level in levels:
        for period in periods:
            await _limit(redis_client, prefix, level, period, tokens="1000000")
    for days_ago in range(31):
        await ledger.record(_usage(10, ts=_NOW - timedelta(days=days_ago)))

    samples: list[float] = []
    for _ in range(200):
        started = time.perf_counter()
        _ = await ledger.check_budget(_SCOPE)
        samples.append((time.perf_counter() - started) * 1000)

    quantiles = statistics.quantiles(samples, n=100)
    _ = sys.stdout.write(
        f"check_budget[{request.node.callspec.id}] "
        f"p50={quantiles[49]:.2f}ms p99={quantiles[98]:.2f}ms\n"
    )
    assert quantiles[98] < _P99_BOUND_MS
