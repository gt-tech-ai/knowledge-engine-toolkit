"""Unit tests for the Redis hot-path ``TokenLedger``.

The async Redis client is mocked.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from opentelemetry.sdk.trace import TracerProvider
from redis.asyncio import Redis
from redis.asyncio.client import Pipeline
from redis.exceptions import ConnectionError as RedisConnectionError

from techai_webutils.clients.token_ledger import (
    TokenLedgerConfig,
    TokenLedgerKind,
    token_ledger_from_config,
)
from techai_webutils.clients.token_ledger.redis import RedisTokenLedger
from techai_webutils.clients.token_ledger.redis.decision import strictest_ceiling
from techai_webutils.clients.token_ledger.redis.scopes import (
    Level,
    ScopeNode,
    ceiling_nodes,
    scope_nodes,
)
from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
from techai_webutils.core.interfaces.token_ledger import (
    LEDGER_UNAVAILABLE_REASON,
    BudgetDecision,
    Enforcement,
    Period,
    UsageRecord,
    UsageScope,
)

_SCRIPTS = 2
_COST_MICROS_HALF_EVEN = 14

_NOW = datetime(2026, 10, 9, 15, 30, tzinfo=UTC)
_SCOPE = UsageScope(org_id="org-1", team_id="t-1", workspace_id="w-1", user_id="u-1")
_VECTORS = (
    Path(__file__).resolve().parents[4] / "testdata" / "settings" / "combine_vectors.json"
)


def _record() -> UsageRecord:
    """One costed generation for ``_SCOPE`` at ``_NOW``.

    Returns:
        The usage record.

    """
    return UsageRecord(
        scope=_SCOPE,
        model="nova-lite",
        operation="generate",
        input_tokens=100,
        output_tokens=20,
        embed_tokens=0,
        cost_usd=Decimal("0.010800"),
        pricing_version="2026-10",
        trace_id="4bf92f3577b34da6a3ce929d0e0e4736",
        ts=_NOW,
    )


def _client() -> tuple[MagicMock, AsyncMock]:
    """Return a mocked async Redis client and the registered record script it hands out.

    Returns:
        A mocked async Redis client.

    """
    script = AsyncMock(return_value=b"1-0")
    client = MagicMock(spec=Redis)
    cast("MagicMock", client.register_script).return_value = script
    return client, script


def _pipeline(client: MagicMock, results: list[object]) -> MagicMock:
    """Attach a non-transactional pipeline mock to ``client``.

    Its ``execute`` returns ``results``.

    Args:
        client: The mocked Redis client.
        results: What the pipeline returns.

    Returns:
        The pipeline mock.

    """
    pipe = MagicMock(spec=Pipeline)
    pipe.__aenter__ = AsyncMock(return_value=pipe)
    pipe.__aexit__ = AsyncMock(return_value=None)
    pipe.execute = AsyncMock(return_value=results)
    cast("MagicMock", client.pipeline).return_value = pipe
    return pipe


@pytest.mark.asyncio
async def test_record_runs_single_script_over_every_scope_node() -> None:
    """Test that ``record`` is one atomic script.

    It covers counters, window expiry and the usage stream.

    **Why this test is important:**
      - One round-trip keeps recording off the hot path's latency, and atomicity means a
        counter never moves without its stream entry (the durable ledger drains the
        stream).

    **What it tests:**
      - the factory builds ``RedisTokenLedger`` for ``kind="redis"`` and registers its two
        scripts (record, admit) once each
      - the script runs with one day-counter key per scope node (org, team, workspace,
        user) then ``token_ledger:usage``, and args ``[expire-at (32 days after the
        day's end, UTC), maxlen, in, out, embed, cost
        micro-dollars, the cost's per-basis field (``cost_micro_usd:list`` for a record
        with no basis), …contract fields (the call kind, step, latency and cache flag
        among them)]``
    """
    client, script = _client()
    ledger = token_ledger_from_config(
        TokenLedgerConfig(kind=TokenLedgerKind.REDIS, stream_maxlen=5000), redis=client
    )

    await ledger.record(_record())

    assert isinstance(ledger, RedisTokenLedger)
    assert cast("MagicMock", client.register_script).call_count == _SCRIPTS
    script.assert_awaited_once_with(
        keys=[
            "token_ledger:c:org-1:org:-:2026-10-09",
            "token_ledger:c:org-1:team:t-1:2026-10-09",
            "token_ledger:c:org-1:workspace:w-1:2026-10-09",
            "token_ledger:c:org-1:user:u-1:2026-10-09",
            "token_ledger:usage",
        ],
        args=[
            int(datetime(2026, 11, 11, tzinfo=UTC).timestamp()),
            5000,
            100,
            20,
            0,
            10800,
            "cost_micro_usd:list",
            "org_id",
            "org-1",
            "team_id",
            "t-1",
            "workspace_id",
            "w-1",
            "user_id",
            "u-1",
            "model",
            "nova-lite",
            "operation",
            "generate",
            "input_tokens",
            "100",
            "output_tokens",
            "20",
            "embed_tokens",
            "0",
            "cost_usd",
            "0.010800",
            "pricing_version",
            "2026-10",
            "trace_id",
            "4bf92f3577b34da6a3ce929d0e0e4736",
            "step",
            "",
            "latency_ms",
            "0",
            "cache_hit",
            "0",
            "ts",
            "2026-10-09T15:30:00Z",
        ],
    )


@pytest.mark.asyncio
async def test_record_error_never_raises() -> None:
    """Test that a Redis failure while recording is counted and swallowed.

    **Why this test is important:**
      - Recording is best-effort on the hot path; a Redis blip must never fail a user's
        answer.

    **What it tests:**
      - with the script raising ``ConnectionError``, ``record`` returns ``None``
      - ``token_ledger_record_failed_total`` is incremented exactly once
    """
    client, script = _client()
    script.side_effect = RedisConnectionError("down")
    failed = MagicMock(spec=MetricCounter)
    metrics = MagicMock(spec=MetricsProvider)
    cast("MagicMock", metrics.counter).return_value = failed
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), metrics=metrics
    )

    assert await ledger.record(_record()) is None

    cast("MagicMock", cast("MagicMock", metrics.counter).assert_called_once_with)(
        "token_ledger_record_failed_total",
        "Token usage records that failed to reach the ledger.",
        [],
    )
    cast("MagicMock", cast("MagicMock", failed.inc).assert_called_once_with)()


@pytest.mark.asyncio
async def test_check_budget_fails_open_on_redis_error() -> None:
    """Test that an unreachable Redis allows the call with a reason naming the outage.

    **Why this test is important:**
      - The ledger must never become the reason an answer fails; enforcement degrades to
        open.

    **What it tests:**
      - with ``execute`` raising, the decision is exactly ``BudgetDecision(True,
        "ledger_unavailable_fail_open", None, None)``
    """
    client, _ = _client()
    pipe = _pipeline(client, [])
    cast("MagicMock", pipe.execute).side_effect = RedisConnectionError("down")
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )

    decision = await ledger.check_budget(_SCOPE)

    assert decision == BudgetDecision(
        allowed=True,
        reason="ledger_unavailable_fail_open",
        remaining_tokens=None,
        remaining_cost_usd=None,
    )


@pytest.mark.asyncio
async def test_record_refusal_failure_never_raises_and_is_counted() -> None:
    """Test that a refusal the stream cannot take is counted, not raised.

    **Why this test is important:**
      - A refusal is recorded on the refusal path itself; a Redis outage there must not
        replace the ``QuotaExceededError`` the caller is about to raise.

    **What it tests:**
      - ``record_refusal`` swallows an ``xadd`` ``ConnectionError``
      - ``token_ledger_record_failed_total`` is incremented once
    """
    client, _ = _client()
    client.xadd = AsyncMock(side_effect=RedisConnectionError("down"))
    failed = MagicMock(spec=MetricCounter)
    metrics = MagicMock(spec=MetricsProvider)
    cast("MagicMock", metrics.counter).return_value = failed
    ledger = RedisTokenLedger(
        client,
        TokenLedgerConfig(kind=TokenLedgerKind.REDIS),
        metrics=metrics,
        clock=lambda: _NOW,
    )

    await ledger.record_refusal(
        _SCOPE, "generate", "budget_exhausted", "org:org-1:monthly"
    )

    cast("MagicMock", failed.inc).assert_called_once_with()


@pytest.mark.asyncio
async def test_record_refusal_carries_its_enforcement() -> None:
    """Test that a refusal's stream entry carries the enforcement that refused it.

    **Why this test is important:**
      - Under a ceiling the level that refused can differ from the budget's own; the
        durable ledger and the refusal panel need the level that applied.

    **What it tests:**
      - with ``Enforcement.SOFT`` the entry has ``enforcement`` = ``soft``
      - with no enforcement the entry has no ``enforcement`` field
    """
    client, _ = _client()
    client.xadd = AsyncMock(return_value=b"1-0")
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )

    await ledger.record_refusal(
        _SCOPE, "generate", "budget_exhausted", "org:-:monthly", Enforcement.SOFT
    )
    await ledger.record_refusal(_SCOPE, "generate", "budget_exhausted", "org:-:monthly")

    calls = cast("AsyncMock", client.xadd).await_args_list
    soft, unset = (cast("dict[str, str]", call.args[1]) for call in calls)
    assert soft["enforcement"] == "soft"
    assert "enforcement" not in unset


@pytest.mark.asyncio
async def test_record_refusal_carries_the_current_trace_id() -> None:
    """Test that a refusal's stream entry carries the trace it was refused in.

    **Why this test is important:**
      - A usage row links to its trace; a refusal row without one cannot be opened from
        the refusal panel, which is where an operator asks why a call was refused.

    **What it tests:**
      - inside a recorded span the entry's ``trace_id`` is that span's 32-hex trace id
      - outside any span it is empty
    """
    client, _ = _client()
    client.xadd = AsyncMock(return_value=b"1-0")
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )
    tracer = TracerProvider().get_tracer("refusal-test")

    with tracer.start_as_current_span("generate") as span:
        await ledger.record_refusal(
            _SCOPE, "generate", "budget_exhausted", "org:-:monthly"
        )
        want = f"{span.get_span_context().trace_id:032x}"
    await ledger.record_refusal(_SCOPE, "generate", "budget_exhausted", "org:-:monthly")

    calls = cast("AsyncMock", client.xadd).await_args_list
    inside, outside = (cast("dict[str, str]", call.args[1]) for call in calls)
    assert inside["trace_id"] == want
    assert not outside["trace_id"]


_SCOPE_NODES = 4
_COUNTER_FIELDS = 7
"""Fields a counter read asks for: three token fields, the total, three bases."""
_PERIODS_PER_NODE = 3


def _limits_then_counters(
    limits: dict[int, dict[bytes, bytes]],
    marker: dict[int, bytes] | None = None,
    *,
    nodes: int = _SCOPE_NODES,
    ceilings: list[bytes | None] | None = None,
    counters: list[list[bytes | None]] | None = None,
) -> MagicMock:
    """Make the next two pipelines return limits (by index), then the counters.

    The limits pipeline reads every (node, period) of the scope (org, team, workspace,
    user by daily, monthly, rolling), then the org's stale-limits marker for the same
    bindings, then each ceiling node's ``ceiling`` field; the counters pipeline answers
    zeros.

    Args:
        limits: The limits hash by position in that order; the rest are empty.
        marker: The marker field's value by the same position; the rest are absent.
        nodes: How many scope nodes the call has.
        ceilings: Each ceiling node's stored ceiling; by default none on each of the
            ``nodes`` scope nodes.
        counters: The counter rows the second pipeline answers; by default zeros for
            each day of one monthly window.

    Returns:
        The pipeline mock.

    """
    pipe = MagicMock(spec=Pipeline)
    pipe.__aenter__ = AsyncMock(return_value=pipe)
    pipe.__aexit__ = AsyncMock(return_value=None)
    size = nodes * _PERIODS_PER_NODE
    stored = [None] * nodes if ceilings is None else ceilings
    pipe.execute = AsyncMock(
        side_effect=[
            [limits.get(i, {}) for i in range(size)]
            + [[(marker or {}).get(i) for i in range(size)]]
            + list(stored),
            counters or [[b"0"] * _COUNTER_FIELDS] * _MONTH_DAYS_SO_FAR,
        ]
    )
    return pipe


_MONTH_DAYS_SO_FAR = 9
"""Days from the 1st through ``_NOW``'s 9th: the counter rows one monthly limit reads."""
_WORKSPACE_MONTHLY = 7
"""Position of workspace-monthly among the limits hashes read for ``_SCOPE``."""


@pytest.mark.asyncio
async def test_check_budget_fails_open_on_malformed_limits() -> None:
    """Test that an unparsable limits hash allows the call instead of raising.

    **Why this test is important:**
      - The limits hash is written by another service; a bad value there must not turn
        every generation for that scope into an error.

    **What it tests:**
      - with ``tokens`` set to ``b"lots"`` the decision is exactly ``BudgetDecision(True,
        "ledger_unavailable_fail_open", None, None)``
    """
    client, _ = _client()
    cast("MagicMock", client.pipeline).return_value = _limits_then_counters({
        _WORKSPACE_MONTHLY: {b"tokens": b"lots"}
    })
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )

    decision = await ledger.check_budget(_SCOPE)

    assert decision == BudgetDecision(
        allowed=True,
        reason="ledger_unavailable_fail_open",
        remaining_tokens=None,
        remaining_cost_usd=None,
    )


@pytest.mark.asyncio
async def test_check_budget_reports_the_budget_enforcement() -> None:
    """Test that the limits hash's ``enforcement`` field reaches the decision.

    **Why this test is important:**
      - The limits hash is how the budget owner tells the hot path an admin's level; a
        ``per_budget`` policy enforces whatever this reads, so an unknown value must read
        as "not known" rather than as some level.

    **What it tests:**
      - a missing field → ``None``; an unknown value (``bogus``) → ``None``
      - a hash holding only ``enforcement`` (no cap) is still ``no_limit``, carrying that
        enforcement
    """
    client, _ = _client()
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )

    async def check(limits: dict[bytes, bytes]) -> BudgetDecision:
        """Check the budget against ``limits`` on the workspace's monthly hash.

        Args:
            limits: The stored limits.

        Returns:
            The budget decision.

        """
        cast("MagicMock", client.pipeline).return_value = _limits_then_counters({
            _WORKSPACE_MONTHLY: limits
        })
        return await ledger.check_budget(_SCOPE)

    missing = await check({b"tokens": b"1000"})
    unknown = await check({b"tokens": b"1000", b"enforcement": b"bogus"})
    uncapped = await check({b"enforcement": b"soft"})

    assert (missing.reason, missing.enforcement) == ("within_budget", None)
    assert (unknown.reason, unknown.enforcement) == ("within_budget", None)
    assert (uncapped.reason, uncapped.enforcement) == ("no_limit", Enforcement.SOFT)


@pytest.mark.asyncio
async def test_record_rounds_cost_half_even() -> None:
    """Test that cost is rounded half-even to micro-dollars.

    **Why this test is important:**
      - Truncating the cost drifts the counters below the durable ledger, which rounds
        half-even.

    **What it tests:**
      - ``cost_usd`` ``0.0000135`` is recorded as 14 micro-dollars (half-even), not 13
    """
    client, script = _client()
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )

    await ledger.record(replace(_record(), cost_usd=Decimal("0.0000135")))

    assert script.await_args is not None
    assert script.await_args.kwargs["args"][5] == _COST_MICROS_HALF_EVEN


@pytest.mark.asyncio
async def test_admit_fails_open_on_redis_error() -> None:
    """Test that an unreachable Redis admits the query with a reason naming the outage.

    **Why this test is important:**
      - The request quota guards a query; its outage must not become a product outage.

    **What it tests:**
      - with the admit script raising ``ConnectionError``, the decision is exactly
        ``BudgetDecision(True, "ledger_unavailable_fail_open", None, None)``
    """
    client, _ = _client()
    cast("MagicMock", client.register_script).return_value = AsyncMock(
        side_effect=RedisConnectionError("down")
    )
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )

    decision = await ledger.admit(_SCOPE)

    assert decision == BudgetDecision(
        allowed=True,
        reason="ledger_unavailable_fail_open",
        remaining_tokens=None,
        remaining_cost_usd=None,
    )


@pytest.mark.asyncio
async def test_a_refusal_carries_the_reset_of_the_budget_that_refused() -> None:
    """Test that an exhausted limit's decision says when that budget frees up.

    **Why this test is important:**
      - The refusal shown to a user must name when to come back; only the ledger knows
        the limit's period and reset day.

    **What it tests:**
      - an exhausted monthly workspace limit refuses with binding
        ``workspace:w-1:monthly`` and ``resets_at`` the first of the next month, UTC
      - a decision that allows the call carries no reset
    """
    client, _ = _client()
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )
    cast("MagicMock", client.pipeline).return_value = _limits_then_counters({
        _WORKSPACE_MONTHLY: {b"tokens": b"0", b"enforcement": b"hard"}
    })
    refused = await ledger.check_budget(_SCOPE)
    cast("MagicMock", client.pipeline).return_value = _limits_then_counters({
        _WORKSPACE_MONTHLY: {b"tokens": b"1000"}
    })
    allowed = await ledger.check_budget(_SCOPE)

    assert (refused.allowed, refused.binding) == (False, "workspace:w-1:monthly")
    assert refused.resets_at == datetime(2026, 11, 1, tzinfo=UTC)
    assert allowed.allowed
    assert allowed.resets_at is None


_TEAM_MONTHLY = 4
"""Position of team-monthly among the limits hashes read for ``_SCOPE``."""


async def _check_with_marker(
    limits: dict[int, dict[bytes, bytes]],
    marker: dict[int, bytes],
    scope: UsageScope = _SCOPE,
    nodes: int = _SCOPE_NODES,
) -> tuple[BudgetDecision, MagicMock]:
    """Check ``scope``'s budget against ``limits`` and the stale-limits ``marker``.

    Args:
        limits: The limits hash by position.
        marker: The marker field's value by position.
        scope: Who the call is charged to.
        nodes: How many scope nodes ``scope`` has.

    Returns:
        The decision and the pipeline that read the limits.

    """
    client, _ = _client()
    pipe = _limits_then_counters(limits, marker, nodes=nodes)
    cast("MagicMock", client.pipeline).return_value = pipe
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )
    return await ledger.check_budget(scope), pipe


@pytest.mark.asyncio
async def test_a_marked_binding_without_its_limits_hash_is_stale() -> None:
    """Test that a marker field whose limits hash is gone reads as a stale binding.

    **Why this test is important:**
      - The refresher that writes limits has stopped or lost the hash; without the marker
        the ledger answers ``no_limit`` and a hard budget silently stops binding.

    **What it tests:**
      - the marker ``token_ledger:m:org-1`` is read in the same pipeline as the limits
        (one round trip), by one ``HMGET`` of every node and period binding
      - ``team:t-1:monthly=hard`` with no limits hash refuses with reason
        ``limits_stale``, binding ``team:t-1:monthly`` and enforcement ``hard``;
        ``soft`` carries ``soft``
      - no marker answers ``no_limit`` as before; a marker beside its limits hash
        evaluates the hash normally
    """
    hard, pipe = await _check_with_marker({}, {_TEAM_MONTHLY: b"hard"})
    soft, _ = await _check_with_marker({}, {_TEAM_MONTHLY: b"soft"})
    none, _ = await _check_with_marker({}, {})
    fresh, _ = await _check_with_marker(
        {_TEAM_MONTHLY: {b"tokens": b"1000"}}, {_TEAM_MONTHLY: b"hard"}
    )

    hmget = cast("MagicMock", pipe.hmget)
    assert hmget.call_count == 1
    key, *fields = cast("list[str]", list(hmget.call_args.args))
    assert key == "token_ledger:m:org-1"
    assert len(fields) == _SCOPE_NODES * _PERIODS_PER_NODE
    assert fields[_TEAM_MONTHLY] == "team:t-1:monthly"
    assert (hard.allowed, hard.reason, hard.binding, hard.enforcement) == (
        False,
        "limits_stale",
        "team:t-1:monthly",
        Enforcement.HARD,
    )
    assert (soft.reason, soft.enforcement) == ("limits_stale", Enforcement.SOFT)
    assert (none.allowed, none.reason) == (True, "no_limit")
    assert (fresh.allowed, fresh.reason) == (True, "within_budget")


@pytest.mark.asyncio
async def test_stale_check_reads_only_the_nodes_the_scope_has() -> None:
    """Test that a scope with no team asks for no team field and fabricates none.

    **Why this test is important:**
      - A call with no admitting team charges no team; reading or inventing a team field
        would refuse it for a budget that is not its own.

    **What it tests:**
      - an org + user scope reads six marker fields, none for a team or workspace
      - a stale org-level field still refuses that scope
    """
    scope = UsageScope(org_id="org-1", user_id="u-1")

    decision, pipe = await _check_with_marker({}, {2: b"hard"}, scope, nodes=2)

    fields = cast("list[str]", list(cast("MagicMock", pipe.hmget).call_args.args))[1:]
    assert fields == [
        "org:-:daily",
        "org:-:monthly",
        "org:-:rolling_30d",
        "user:u-1:daily",
        "user:u-1:monthly",
        "user:u-1:rolling_30d",
    ]
    assert (decision.reason, decision.binding) == ("limits_stale", "org:-:rolling_30d")


@pytest.mark.asyncio
async def test_an_exhausted_limit_at_least_as_strict_as_a_stale_one_wins() -> None:
    """Test the precedence between a real refusal and a stale marker.

    **Why this test is important:**
      - A budget that is verifiably spent must be reported as spent, with its reset, not
        hidden behind a stale marker of the same or lower strictness.

    **What it tests:**
      - an exhausted hard workspace limit beats a stale soft team field
        (``budget_exhausted``); a stale hard field beats an exhausted soft limit
      - a stale field beside a readable limit with room keeps that limit's remaining
        allowance on the stale decision (the cost-aware ranker reads it)
    """
    spent_hard = {_WORKSPACE_MONTHLY: {b"tokens": b"0", b"enforcement": b"hard"}}
    spent_soft = {_WORKSPACE_MONTHLY: {b"tokens": b"0", b"enforcement": b"soft"}}

    exhausted, _ = await _check_with_marker(spent_hard, {_TEAM_MONTHLY: b"soft"})
    stale, _ = await _check_with_marker(spent_soft, {_TEAM_MONTHLY: b"hard"})
    roomy, _ = await _check_with_marker(
        {_WORKSPACE_MONTHLY: {b"tokens": b"1000"}}, {_TEAM_MONTHLY: b"soft"}
    )

    assert (exhausted.reason, exhausted.binding) == (
        "budget_exhausted",
        "workspace:w-1:monthly",
    )
    assert (stale.reason, stale.binding) == ("limits_stale", "team:t-1:monthly")
    assert (roomy.reason, roomy.remaining_tokens) == ("limits_stale", 1000)


_TEAMS_SCOPE = replace(_SCOPE, team_ids=("t-1", "t2"))
"""``_SCOPE`` whose caller also belongs to team ``t2``: five ceiling nodes."""


def test_ceiling_nodes_add_every_team_once() -> None:
    """Test that the ceiling nodes are the charged nodes plus each further team, once.

    **Why this test is important:**
      - A caller in several teams is bound by every team's ceiling though only one team
        is charged; a missing team lets its ceiling be bypassed, a repeated one reads
        the same key twice.

    **What it tests:**
      - with no ``team_ids`` the ceiling nodes equal ``scope_nodes``
      - ``team_ids`` ``("t-1", "t2")`` adds only ``team:t2``, after the charged nodes
    """
    assert ceiling_nodes(_SCOPE) == scope_nodes(_SCOPE)
    assert ceiling_nodes(_TEAMS_SCOPE) == [
        *scope_nodes(_SCOPE),
        ScopeNode("team", "t2"),
    ]


def _scope_node(name: str) -> ScopeNode:
    """Read a vector's ``"<level>:<id>"`` node as a ledger scope node.

    Args:
        name: The vector's node, such as ``group:t2``.

    Returns:
        The scope node; levels the ledger lacks read as a team.

    """
    level, node_id = name.split(":", 1)
    levels: dict[str, Level] = {
        "root": "org",
        "space": "workspace",
        "member": "user",
    }
    return ScopeNode(levels.get(level, "team"), node_id)


def test_ledger_ceiling_matches_combine_vectors() -> None:
    """Test that the ledger folds ceilings exactly as the shared settings vectors say.

    **Why this test is important:**
      - The ceiling is a settings constraint resolved in Go and enforced here; the
        vectors both languages read keep the two from picking different ceilings.

    **What it tests:**
      - for each vector marked ``ceiling``, ``strictest_ceiling`` returns its expected
        value (``None`` when it has none)
    """
    vectors = cast(
        "list[dict[str, object]]", json.loads(_VECTORS.read_text(encoding="utf-8"))
    )
    cases = [v for v in vectors if v.get("ceiling")]
    assert cases
    for vector in cases:
        entries = cast("list[dict[str, str]]", vector["entries"])
        read: list[tuple[ScopeNode, str | None]] = [
            (_scope_node(e["node"]), e.get("value")) for e in entries
        ]
        expect = cast("dict[str, object]", vector["expect"])["value"]
        got = strictest_ceiling(read)
        assert (None if got is None else got.value) == expect, vector["name"]


def _ledger(client: MagicMock) -> RedisTokenLedger:
    """Build a Redis ledger on ``client`` at ``_NOW``.

    Args:
        client: The mocked Redis client.

    Returns:
        The ledger.

    """
    return RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )


async def _check_with_ceilings(
    ceilings: list[bytes | None],
    limits: dict[int, dict[bytes, bytes]],
    marker: dict[int, bytes] | None = None,
) -> BudgetDecision:
    """Check ``_TEAMS_SCOPE``'s budget with ``ceilings`` stored on its five nodes.

    Args:
        ceilings: The ``ceiling`` field of org, team t-1, workspace, user and team t2.
        limits: The limits hash by position.
        marker: The stale-limits marker by position.

    Returns:
        The budget decision.

    """
    client, _ = _client()
    cast("MagicMock", client.pipeline).return_value = _limits_then_counters(
        limits, marker, ceilings=ceilings
    )
    return await _ledger(client).check_budget(_TEAMS_SCOPE)


_ORG_MONTHLY = 1
"""Position of org-monthly among the limits hashes read for ``_SCOPE``."""


@pytest.mark.asyncio
async def test_check_budget_floors_at_the_strictest_ceiling() -> None:
    """Test that a budget decision's enforcement is floored at the strictest ceiling.

    **Why this test is important:**
      - A lower node must never weaken the enforcement set above it: an org set to
        ``hard`` refuses every exhausted budget under it, whatever a team below says,
        and the floor must not move which budget binds.

    **What it tests:**
      - org ``hard``, workspace ``soft`` and team t2 ``shadow`` ceilings over an
        exhausted org budget storing ``soft`` refuse with enforcement ``hard`` and
        binding ``org:-:monthly`` unchanged, carrying the ceiling ``hard`` for the
        policy
      - with no ceiling the refusal stays ``soft`` and carries none; a ``shadow``
        ceiling floors nothing
      - a stale binding is floored too; a malformed ceiling (``loud``) is none
    """
    exhausted = {_ORG_MONTHLY: {b"tokens": b"0", b"enforcement": b"soft"}}
    none: list[bytes | None] = [None] * 5

    floored = await _check_with_ceilings(
        [b"hard", None, b"soft", None, b"shadow"], exhausted
    )
    unfloored = await _check_with_ceilings(none, exhausted)
    shadow = await _check_with_ceilings([b"shadow", *none[1:]], exhausted)
    malformed = await _check_with_ceilings([b"loud", *none[1:]], exhausted)
    stale = await _check_with_ceilings([b"hard", *none[1:]], {}, {_TEAM_MONTHLY: b"soft"})

    assert (floored.allowed, floored.binding, floored.enforcement, floored.ceiling) == (
        False,
        "org:-:monthly",
        Enforcement.HARD,
        Enforcement.HARD,
    )
    assert (unfloored.enforcement, unfloored.ceiling) == (Enforcement.SOFT, None)
    assert shadow.enforcement == Enforcement.SOFT
    assert malformed.enforcement == Enforcement.SOFT
    assert (stale.reason, stale.enforcement) == ("limits_stale", Enforcement.HARD)


_ADMIT_REPLY = [b"1", b"2", b"soft"] + [b"0", b"0", b""] * 3
"""The admit script's reply: the org is over a soft rpm of 1; no other node is limited."""


async def _admit_with_ceilings(ceiling_read: list[object] | Exception) -> BudgetDecision:
    """Admit ``_TEAMS_SCOPE`` with the ceiling pipeline answering ``ceiling_read``.

    Args:
        ceiling_read: The ceilings of org, team t-1, workspace, user and team t2, or
            the error the pipeline raises.

    Returns:
        The quota decision.

    """
    client, _ = _client()
    cast("MagicMock", client.register_script).return_value = AsyncMock(
        return_value=_ADMIT_REPLY
    )
    pipe = _pipeline(client, [])
    pipe.execute = AsyncMock(
        side_effect=ceiling_read
        if isinstance(ceiling_read, Exception)
        else [ceiling_read]
    )
    return await _ledger(client).admit(_TEAMS_SCOPE)


@pytest.mark.asyncio
async def test_admit_floors_at_the_strictest_ceiling() -> None:
    """Test that a quota refusal is floored at the strictest ceiling.

    **Why this test is important:**
      - The request quota and the budget share one ceiling, so a ``hard`` ceiling on a
        caller's team must make a soft rpm refusal hard. An unreadable ceiling is a
        ledger error: serving the refusal at its own level would let a ``shadow`` rpm
        through where an unread ``hard`` ceiling refuses it.

    **What it tests:**
      - an org over a ``soft`` rpm with team t2's ceiling ``hard`` refuses with
        ``quota_exceeded``, binding ``org:-:rpm``, enforcement ``hard``
      - a ``shadow`` ceiling leaves it ``soft``
      - when the ceiling read raises, ``admit`` answers the failed-open decision
        (``ledger_unavailable_fail_open``), for the policy's ledger-error rule
    """
    floored = await _admit_with_ceilings([None, None, None, None, b"hard"])
    shadow = await _admit_with_ceilings([b"shadow", None, None, None, None])
    failed = await _admit_with_ceilings(RedisConnectionError("down"))

    assert (floored.allowed, floored.reason, floored.binding, floored.enforcement) == (
        False,
        "quota_exceeded",
        "org:-:rpm",
        Enforcement.HARD,
    )
    assert shadow.enforcement == Enforcement.SOFT
    assert (failed.allowed, failed.reason) == (True, LEDGER_UNAVAILABLE_REASON)


def _counter_row(
    *,
    total: int | None = None,
    list_micros: int | None = None,
    contract: int | None = None,
    shadow: int | None = None,
) -> list[bytes | None]:
    """Return one day's counter ``HMGET`` reply: 100 tokens and the given cost fields.

    A field left ``None`` is absent from the hash; ``total`` defaults to the sum of the
    per-basis fields, as the record script writes it.

    Args:
        total: The deprecated all-basis ``cost_micro_usd``.
        list_micros: ``cost_micro_usd:list``.
        contract: ``cost_micro_usd:contract``.
        shadow: ``cost_micro_usd:shadow``.

    Returns:
        The reply, in ``COUNTER_FIELDS`` order.

    """
    bases = (list_micros, contract, shadow)
    if total is None:
        total = sum(b or 0 for b in bases)

    def encode(value: int | None) -> bytes | None:
        """Encode one field as Redis returns it.

        Args:
            value: The field's value, or ``None`` when absent.

        Returns:
            The encoded value, or ``None``.

        """
        return None if value is None else str(value).encode()

    return [b"100", b"0", b"0", encode(total), *(encode(b) for b in bases)]


async def _check_spend(row: list[bytes | None], cost_usd: bytes) -> BudgetDecision:
    """Check ``_SCOPE`` against a workspace monthly cost limit with ``row`` spent today.

    Args:
        row: Today's counter reply; the month's other days are empty.
        cost_usd: The limit's ``cost_usd``.

    Returns:
        The budget decision.

    """
    client, _ = _client()
    empty: list[bytes | None] = [None] * _COUNTER_FIELDS
    pipe = _limits_then_counters(
        {_WORKSPACE_MONTHLY: {b"cost_usd": cost_usd, b"enforcement": b"hard"}},
        counters=[empty] * (_MONTH_DAYS_SO_FAR - 1) + [row],
    )
    cast("MagicMock", client.pipeline).return_value = pipe
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )
    return await ledger.check_budget(_SCOPE)


@pytest.mark.asyncio
async def test_record_counts_the_cost_under_its_price_basis() -> None:
    """Test that ``record`` sends the record's per-basis cost field to the script.

    **Why this test is important:**
      - A budget meters one basis; a cost counted under the wrong basis is metered (or
        skipped) wrongly, so the field must follow the record's ``price_basis``.

    **What it tests:**
      - ``shadow`` and ``contract`` records name ``cost_micro_usd:shadow`` and
        ``cost_micro_usd:contract``; an unknown basis counts as ``cost_micro_usd:list``
    """
    client, script = _client()
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )

    for basis in ("shadow", "contract", "bogus"):
        await ledger.record(replace(_record(), price_basis=basis))

    fields = [call.kwargs["args"][6] for call in script.await_args_list]
    assert fields == [
        "cost_micro_usd:shadow",
        "cost_micro_usd:contract",
        "cost_micro_usd:list",
    ]


@pytest.mark.asyncio
async def test_a_cost_limit_meters_billed_spend_and_never_adds_shadow() -> None:
    """Test that billed spend alone is metered when a window has any.

    **Why this test is important:**
      - Shadow prices are notional; adding them to money owed overstates spend and
        refuses calls a budget can still afford.

    **What it tests:**
      - 3,000 list micro-dollars beside 9,000,000 shadow ones against a $0.01 limit
        leave $0.007 and allow the call
    """
    decision = await _check_spend(
        _counter_row(list_micros=3_000, shadow=9_000_000), b"0.01"
    )

    assert (decision.allowed, decision.remaining_cost_usd) == (True, Decimal("0.007"))


@pytest.mark.asyncio
async def test_a_cost_limit_meters_shadow_spend_when_nothing_is_billed() -> None:
    """Test that a window with only shadow spend meters it, so its budget trips.

    **Why this test is important:**
      - A scope served only by self-hosted models has no billed spend; metering billed
        alone would leave its budgets unable to refuse anything.

    **What it tests:**
      - 20,000 shadow micro-dollars against a hard $0.01 limit refuse the call with
        ``budget_exhausted`` and binding ``workspace:w-1:monthly``
    """
    decision = await _check_spend(_counter_row(shadow=20_000), b"0.01")

    assert (decision.allowed, decision.reason, decision.binding) == (
        False,
        "budget_exhausted",
        "workspace:w-1:monthly",
    )


@pytest.mark.asyncio
async def test_a_cost_limit_meters_contract_spend_as_billed() -> None:
    """Test that contract spend is billed spend, with or without list spend.

    **Why this test is important:**
      - A negotiated price is money owed; a deployment billed only on contract must be
        metered on it, not fall through to shadow.

    **What it tests:**
      - 4,000 contract micro-dollars (with 50,000 shadow) leave $0.006 of $0.01
      - 2,000 list plus 4,000 contract leave $0.004
    """
    contract = await _check_spend(_counter_row(contract=4_000, shadow=50_000), b"0.01")
    both = await _check_spend(_counter_row(list_micros=2_000, contract=4_000), b"0.01")

    assert contract.remaining_cost_usd == Decimal("0.006")
    assert both.remaining_cost_usd == Decimal("0.004")


@pytest.mark.asyncio
async def test_a_hash_with_only_the_total_still_reads_as_billed() -> None:
    """Test that a counter hash from before the per-basis fields still meters.

    **Why this test is important:**
      - During a rollout, hashes written by the earlier layout carry only
        ``cost_micro_usd``; dropping that spend would reset budgets mid-window.

    **What it tests:**
      - a hash holding only ``cost_micro_usd`` 4,000 leaves $0.006 of $0.01
      - a hash whose total exceeds its per-basis fields (an earlier writer beside a
        current one) meters the excess under the headline basis: total 6,000 with
        2,000 shadow meters 6,000 shadow, leaving $0.004
    """
    legacy = await _check_spend(_counter_row(total=4_000), b"0.01")
    mixed = await _check_spend(_counter_row(total=6_000, shadow=2_000), b"0.01")

    assert legacy.remaining_cost_usd == Decimal("0.006")
    assert mixed.remaining_cost_usd == Decimal("0.004")


@pytest.mark.asyncio
async def test_unattributed_spend_never_hides_shadow_spend_from_a_hard_limit() -> None:
    """Test that spend from before the per-basis fields cannot turn a budget inert.

    **Why this test is important:**
      - Spend recorded before the per-basis fields has no basis. Counted as list, it
        made a window served by self-hosted models read as billed, so the shadow spend
        recorded since was never metered and a hard limit kept serving far past its cap.

    **What it tests:**
      - one day holding only ``cost_micro_usd`` 1,000 and another holding 24,000 shadow
        micro-dollars against a hard $0.01 limit refuse the call with
        ``budget_exhausted``
    """
    client, _ = _client()
    empty: list[bytes | None] = [None] * _COUNTER_FIELDS
    pipe = _limits_then_counters(
        {_WORKSPACE_MONTHLY: {b"cost_usd": b"0.01", b"enforcement": b"hard"}},
        counters=[_counter_row(total=1_000)]
        + [empty] * (_MONTH_DAYS_SO_FAR - 2)
        + [_counter_row(shadow=24_000)],
    )
    cast("MagicMock", client.pipeline).return_value = pipe
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )

    decision = await ledger.check_budget(_SCOPE)

    assert (decision.allowed, decision.reason) == (False, "budget_exhausted")


@pytest.mark.asyncio
async def test_usage_reports_cost_per_basis_and_the_metered_cost() -> None:
    """Test that ``usage`` splits the cost by basis and names the metered bases.

    **Why this test is important:**
      - A reader showing a budget's spend must show what the budget meters, not the
        sum of every basis.

    **What it tests:**
      - a day with 3,000 list and 9,000 shadow micro-dollars reports ``cost_usd``
        $0.012 (every basis), ``cost_by_basis`` per basis, ``metered_bases``
        ``("list", "contract")`` and ``metered_cost_usd`` $0.003
    """
    client, _ = _client()
    _ = _pipeline(client, [_counter_row(list_micros=3_000, shadow=9_000)])
    ledger = RedisTokenLedger(
        client, TokenLedgerConfig(kind=TokenLedgerKind.REDIS), clock=lambda: _NOW
    )

    summary = await ledger.usage(_SCOPE, Period.DAILY)

    assert summary.cost_usd == Decimal("0.012")
    assert summary.cost_by_basis == {
        "list": Decimal("0.003"),
        "contract": Decimal(0),
        "shadow": Decimal("0.009"),
    }
    assert summary.metered_bases == ("list", "contract")
    assert summary.metered_cost_usd == Decimal("0.003")
