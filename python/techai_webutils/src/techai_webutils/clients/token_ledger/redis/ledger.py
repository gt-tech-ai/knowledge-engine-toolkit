"""``RedisTokenLedger`` — the hot-path ``TokenLedger`` over the app's async Redis client.

Layout (``<prefix>`` is ``TokenLedgerConfig.redis_prefix``, ``token_ledger`` by default).
A call's ``UsageScope`` belongs to up to four **nodes** — the org (``org:-``), its team,
workspace and user (``team:<id>``, ``workspace:<id>``, ``user:<id>``):

- **Counters** — a hash per node and UTC day, ``<prefix>:c:{org}:{level}:{id}:{day}``
  (``2026-12-09``), with integer fields ``input_tokens``, ``output_tokens``,
  ``embed_tokens``, and the cost in micro-dollars per price basis,
  ``cost_micro_usd:list``, ``cost_micro_usd:contract`` and ``cost_micro_usd:shadow``
  (the record's ``price_basis``; an empty or unknown one counts as ``list``). The
  all-basis total ``cost_micro_usd`` is still written beside them but is
  **deprecated**: it adds notional shadow spend to money owed, so no budget reads it,
  and a reader of the earlier layout should move to the per-basis fields. On read, what
  the total holds beyond the per-basis fields (spend recorded before they existed)
  counts as ``list``. One record increments every node of its scope; each hash expires
  32 days after its day. A period is a **sum of days**: ``daily`` is today,
  ``rolling_30d`` the last 30 days, ``monthly`` the days since the limit's reset day
  (1-28, default 1).
- **Limits** — a hash per node and period, ``<prefix>:l:{org}:{level}:{id}:{period}``,
  with optional fields ``tokens`` (integer), ``cost_usd`` (decimal string),
  ``enforcement`` (``shadow``, ``soft`` or ``hard``: the limit's own level, reported on
  the decision; missing or unknown is ``None``), ``reset_day`` (monthly) and ``rpm``
  (requests per minute), written by the durable ledger's owner. A missing cap is no limit.
- **Stale-limits marker** — one hash per org, ``<prefix>:m:<org>``, with a field per
  capped limit, ``<level>:<id>:<period>`` (``team:t1:monthly``; the org node's id is
  ``-``), whose value is that limit's enforcement (``shadow``, ``soft`` or ``hard``),
  written by the limits' owner beside the limits hash and left in place when the limits
  expire. A marked limit whose limits hash is absent is **stale**: a ``hard`` one refuses
  the call (``limits_stale``) whatever the ledger-error policy says, a ``soft`` or
  ``shadow`` one is served and counted. An org with no marker behaves as before.
- **Enforcement ceiling** — a hash per node, ``<prefix>:p:{org}:{level}:{id}``, with
  the field ``ceiling`` (``shadow``, ``soft`` or ``hard``), written by the settings
  owner. ``check_budget`` reads it in the limits pipeline and ``admit`` on a refusal, on
  the scope's nodes and on a team node for every team in ``UsageScope.team_ids`` (the
  caller is bound by each of its teams though only ``team_id`` is charged). The
  strictest ceiling (``shadow`` < ``soft`` < ``hard``: ``hard`` on any node wins)
  floors the decision's stored ``enforcement`` after the deciding limit is chosen, so
  ``binding`` is unchanged, and rides on the decision as ``ceiling``, where the budget
  policy floors whatever level it applies; a lower node can only tighten. A missing or
  unknown value is no ceiling, ``shadow`` floors nothing, and an unreadable ceiling on
  ``admit`` leaves the refusal at its own level (it already refuses). ``team_ids`` only
  tightens, so it must list every one of the caller's own memberships, never request
  input.
- **Request counters** — ``<prefix>:r:{org}:{level}:{id}:{minute}``, one ``INCR`` per
  ``admit`` at each node that has an ``rpm``, expiring after 120 s.
- **Usage stream** — ``TokenLedgerConfig.stream``; one entry per record with the fields
  ``org_id, team_id, workspace_id, user_id, model, operation`` (the ``CallKind``),
  ``input_tokens, output_tokens, embed_tokens, cost_usd`` (decimal string),
  ``pricing_version, trace_id, step`` (the pipeline step), ``latency_ms, cache_hit``
  (``1`` or ``0``), ``ts`` (RFC 3339 UTC), plus — only when set — ``pricing_model``,
  ``price_basis`` (``list``, ``contract`` or ``shadow``), ``reason``, ``binding`` and
  ``enforcement`` (a refusal's), and the gateway's route as ``route_decider, route_reason,
  route_confidence, route_escalated`` (``1`` or ``0``), ``route_task_class,
  route_served_model, route_policy_commit`` (the commit of the stored routing policy the
  call was planned under). It is trimmed with ``XADD MAXLEN ~``; the durable ledger
  drains it (at-least-once). A refused call (``record_refusal``) is a zero-token entry
  with ``operation=refusal``, model ``none``, its ``step``, ``reason``, ``binding``
  and, when known, the ``enforcement`` that refused; it touches no counter.

``check_budget`` reads every node's limits for the three periods in one pipeline, then
only the daily counters the present limits need, and **the most restrictive limit
decides**: any exhausted limit refuses (the decision carries the strictest enforcement
among the exhausted ones, and ``binding`` names the limit as ``<level>:<id>:<period>``);
otherwise a stale marked limit refuses or is reported (see above), else the decision
reports the tightest remaining allowance. A cost limit meters the **headline basis** of
its window: billed spend (``list`` plus ``contract``) whenever the window has any, else
shadow spend, never the two summed, so a scope served only by self-hosted models still
has budgets that trip. ``admit`` counts one
request per scope node with an ``rpm`` in one script and refuses the call over the
quota (``quota_exceeded``, binding ``<level>:<id>:rpm``).

``record`` is one Lua script (every node's counters + expiry + the stream entry in one
atomic round-trip; redis-py runs it with ``EVALSHA`` and loads it on a cache miss).
Because the script touches several keys and the shared stream, it needs a non-cluster
Redis. ``record``, ``check_budget`` and ``admit`` fail open (a Redis error or an
unparsable limits hash allows the call); the cost counters take the record's cost rounded
half-even to the micro-dollar, as ``cost_of`` rounds it; ``usage`` is an approximate
snapshot of the counters, with the cost per basis and the metered bases — the
authoritative aggregate is the durable ledger behind a consumer-supplied kind.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import TYPE_CHECKING, cast, final, override

from techai_webutils.clients.token_ledger.redis.decision import (
    COUNTER_FIELDS,
    ENFORCEMENT_RANK,
    MICROS,
    Counters,
    cost_field,
    decide,
    floored,
    parse_enforcement,
    parse_limits,
    standing,
    strictest_ceiling,
    strictest_enforcement,
)
from techai_webutils.clients.token_ledger.redis.entry import (
    stream_entry,
    text,
    utcnow,
)
from techai_webutils.clients.token_ledger.redis.scopes import (
    COUNTER_TTL_DAYS,
    ScopeNode,
    ceiling_nodes,
    clamp_reset_day,
    scope_nodes,
    window_days,
)
from techai_webutils.core.errors.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.token_ledger import (
    LEDGER_UNAVAILABLE_REASON,
    LIMITS_STALE_REASON,
    REFUSAL_MODEL,
    BudgetDecision,
    CallKind,
    Enforcement,
    Period,
    TokenLedger,
    UsageRecord,
    UsageScope,
    UsageSummary,
)
from techai_webutils.foundation.lifecycle import NoOpAsyncResource
from techai_webutils.foundation.logger.logger import get_logger
from techai_webutils.foundation.tokens.cost import MICRO_DOLLAR, parse_basis
from techai_webutils.foundation.tracer.propagate import current_trace_id

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import date

    from redis.asyncio import Redis
    from redis.typing import EncodableT, FieldT

    from techai_webutils.clients.token_ledger.config import TokenLedgerConfig
    from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider

_PERIODS = (Period.DAILY, Period.MONTHLY, Period.ROLLING_30D)
"""The periods a node can carry a limit for, in the order ties are broken."""

_RATE_TTL_SECONDS = 120
"""How long a minute's request counter lives (a minute plus slack)."""

QUOTA_EXCEEDED_REASON = "quota_exceeded"
"""The ``BudgetDecision.reason`` of an ``admit`` over a node's request quota."""

RECORD_SCRIPT = """
local nodes = #KEYS - 1
for i = 1, nodes do
  redis.call('HINCRBY', KEYS[i], 'input_tokens', ARGV[3])
  redis.call('HINCRBY', KEYS[i], 'output_tokens', ARGV[4])
  redis.call('HINCRBY', KEYS[i], 'embed_tokens', ARGV[5])
  redis.call('HINCRBY', KEYS[i], ARGV[7], ARGV[6])
  redis.call('HINCRBY', KEYS[i], 'cost_micro_usd', ARGV[6])
  redis.call('EXPIREAT', KEYS[i], ARGV[1])
end
local fields = {}
for i = 8, #ARGV do fields[#fields + 1] = ARGV[i] end
return redis.call('XADD', KEYS[#KEYS], 'MAXLEN', '~', ARGV[2], '*', unpack(fields))
"""
"""Atomically increment every scope node's day counters, set their expiry and append the
usage entry. ``KEYS`` are the node counters then the stream; ``ARGV`` is the expiry,
the stream's ``MAXLEN``, the input, output and embed tokens, the cost in micro-dollars,
the cost's per-basis field, then the stream entry's fields and values. The cost goes to
its basis's field and to the deprecated all-basis total."""

ADMIT_SCRIPT = """
local out = {}
for i = 1, #KEYS, 4 do
  local rpm, enforcement = 0, ''
  for j = 0, 2 do
    local value = tonumber(redis.call('HGET', KEYS[i + j], 'rpm'))
    if value and value > 0 and (rpm == 0 or value < rpm) then
      rpm = value
      enforcement = redis.call('HGET', KEYS[i + j], 'enforcement') or ''
    end
  end
  local count = 0
  if rpm > 0 then
    count = redis.call('INCR', KEYS[i + 3])
    if count == 1 then redis.call('EXPIRE', KEYS[i + 3], tonumber(ARGV[1])) end
  end
  out[#out + 1] = rpm
  out[#out + 1] = count
  out[#out + 1] = enforcement
end
return out
"""
"""Count one request per scope node that has an ``rpm`` limit. ``KEYS`` are, per node, its
three limits hashes (daily, monthly, rolling) then its minute's request counter; the reply
is ``rpm, count, enforcement`` per node (``rpm`` 0 when the node has no quota)."""


@dataclass(frozen=True, slots=True)
class _Stale:
    """A limit the marker names whose limits hash is gone."""

    binding: str
    """The marked limit, ``<level>:<id>:<period>``."""
    enforcement: Enforcement | None
    """The level the marker stores for it, or ``None`` when it is unreadable."""

    def decision(self, found: BudgetDecision | None = None) -> BudgetDecision:
        """Return the decision a stale limit gives: refused, its level on it.

        Args:
            found: The decision the readable limits gave, whose remaining allowance the
                stale decision keeps (a ranker reads it); ``None`` when none was read.

        Returns:
            A ``limits_stale`` decision naming this limit; the caller's policy decides
            whether it refuses.

        """
        return BudgetDecision(
            allowed=False,
            reason=LIMITS_STALE_REASON,
            remaining_tokens=None if found is None else found.remaining_tokens,
            remaining_cost_usd=None if found is None else found.remaining_cost_usd,
            enforcement=self.enforcement,
            binding=self.binding,
        )


@final
class RedisTokenLedger(NoOpAsyncResource, TokenLedger):
    """``TokenLedger`` on Redis counters and a usage stream (``kind="redis"``).

    The Redis client is the app's own (injected); its lifecycle belongs to the composition
    root, so this ledger's async context is a no-op.
    """

    def __init__(
        self,
        redis: Redis,
        config: TokenLedgerConfig,
        *,
        metrics: MetricsProvider | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        """Bind the client and config, register the scripts and the failure counter.

        ``clock`` returns the current UTC time the budget windows are read at (injected
        for tests).

        Args:
            redis: The Redis client.
            config: The key prefix and the stream.
            metrics: Where the failure counter is created.
            clock: Reads the current time.

        """
        self._redis = redis
        self._config = config
        self._clock = clock
        self._script = redis.register_script(RECORD_SCRIPT)
        self._admit_script = redis.register_script(ADMIT_SCRIPT)
        self._logger = get_logger("token_ledger")
        self._failed: MetricCounter | None = None
        if metrics is not None:
            self._failed = metrics.counter(
                "token_ledger_record_failed_total",
                "Token usage records that failed to reach the ledger.",
                [],
            )

    def _counter_key(self, org: str, node: ScopeNode, day: date) -> str:
        """Return the counter hash key of ``node`` on ``day``.

        Args:
            org: The organization.
            node: The scope node.
            day: The UTC day.

        Returns:
            The counter hash key.

        """
        return f"{self._config.redis_prefix}:c:{org}:{node.key()}:{day.isoformat()}"

    def _limits_key(self, org: str, node: ScopeNode, period: Period) -> str:
        """Return the limits hash key of ``node`` for ``period``.

        Args:
            org: The organization.
            node: The scope node.
            period: The budget period.

        Returns:
            The limits hash key.

        """
        return f"{self._config.redis_prefix}:l:{org}:{node.key()}:{period.value}"

    def _marker_key(self, org: str) -> str:
        """Return the key of ``org``'s stale-limits marker hash.

        Args:
            org: The organization.

        Returns:
            The marker hash key.

        """
        return f"{self._config.redis_prefix}:m:{org}"

    def _ceiling_key(self, org: str, node: ScopeNode) -> str:
        """Return the key of ``node``'s enforcement-ceiling hash.

        Args:
            org: The organization.
            node: The scope node.

        Returns:
            The ceiling hash key.

        """
        return f"{self._config.redis_prefix}:p:{org}:{node.key()}"

    def _rate_key(self, org: str, node: ScopeNode, now: datetime) -> str:
        """Return the request counter key of ``node`` for ``now``'s minute.

        Args:
            org: The organization.
            node: The scope node.
            now: The current time.

        Returns:
            The request counter key.

        """
        minute = int(now.timestamp()) // 60
        return f"{self._config.redis_prefix}:r:{org}:{node.key()}:{minute}"

    @override
    async def record(self, usage: UsageRecord) -> None:
        """Increment every scope node's day counters and append the usage in one script.

        It never raises.

        Args:
            usage: One call's tokens and cost.

        """
        scope = usage.scope
        day = usage.ts.astimezone(UTC).date()
        expire_at = int(
            (
                datetime(day.year, day.month, day.day, tzinfo=UTC)
                + timedelta(days=COUNTER_TTL_DAYS + 1)
            ).timestamp()
        )
        args: list[str | int] = [
            expire_at,
            self._config.stream_maxlen,
            usage.input_tokens,
            usage.output_tokens,
            usage.embed_tokens,
            int(usage.cost_usd.quantize(MICRO_DOLLAR, rounding=ROUND_HALF_EVEN) * MICROS),
            cost_field(parse_basis(usage.price_basis)),
        ]
        for key, value in stream_entry(usage).items():
            args += [key, value]
        keys = [self._counter_key(scope.org_id, n, day) for n in scope_nodes(scope)]
        try:
            await self._script(keys=[*keys, self._config.stream], args=args)
        except Exception:
            if self._failed is not None:
                self._failed.inc()
            self._logger.warning(
                "token usage record failed", org_id=scope.org_id, exc_info=True
            )

    @override
    async def record_refusal(
        self,
        scope: UsageScope,
        step: str,
        reason: str,
        binding: str,
        enforcement: Enforcement | None = None,
    ) -> None:
        """Append a zero-token ``refusal`` entry to the usage stream; never raises.

        It touches no counter: a refused call used nothing. The entry carries the trace
        the call was refused in (empty outside a span), as a usage entry does.

        Args:
            scope: Who the refused call was charged to.
            step: The pipeline step that was refused.
            reason: The machine reason (``budget_exhausted``, ``quota_exceeded``, …).
            binding: The limit that refused, ``<level>:<id>:<period>``.
            enforcement: The level that refused (``soft`` or ``hard``); ``None`` when
                the decision carried none.

        """
        entry = stream_entry(
            UsageRecord(
                scope=scope,
                model=REFUSAL_MODEL,
                operation=CallKind.REFUSAL,
                input_tokens=0,
                output_tokens=0,
                ts=self._clock(),
                trace_id=current_trace_id(),
                step=step,
                reason=reason,
                binding=binding,
                enforcement=enforcement,
            )
        )
        try:
            _ = await self._redis.xadd(
                self._config.stream,
                cast("dict[FieldT, EncodableT]", entry),
                maxlen=self._config.stream_maxlen,
                approximate=True,
            )
        except Exception:
            if self._failed is not None:
                self._failed.inc()
            self._logger.warning(
                "token refusal record failed", org_id=scope.org_id, exc_info=True
            )

    async def _read_limits(
        self, org: str, nodes: list[ScopeNode], ceilings: list[ScopeNode]
    ) -> tuple[
        list[tuple[ScopeNode, Period, dict[str, str]]],
        list[_Stale],
        list[tuple[ScopeNode, str | None]],
    ]:
        """Read the limits, the stale-limits marker and the ceilings in one pipeline.

        Args:
            org: The organization.
            nodes: The scope's nodes.
            ceilings: The nodes whose enforcement ceiling floors the decision.

        Returns:
            Each (node, period) that has a limits hash, with its fields; each one the
            marker names whose limits hash is absent; and each ceiling node with its
            stored ceiling, or ``None``.

        """
        pairs = [(node, period) for node in nodes for period in _PERIODS]
        async with self._redis.pipeline(transaction=False) as pipe:
            for node, period in pairs:
                _ = pipe.hgetall(self._limits_key(org, node, period))
            _ = pipe.hmget(
                self._marker_key(org),
                *[f"{node.key()}:{period.value}" for node, period in pairs],
            )
            for node in ceilings:
                _ = pipe.hget(self._ceiling_key(org, node), "ceiling")
            results = cast("list[object]", await pipe.execute())
        replies, marks = results[: len(pairs)], results[len(pairs)]
        stored = cast("list[bytes | str | None]", results[len(pairs) + 1 :])
        read_ceilings = [
            (node, text(raw)) for node, raw in zip(ceilings, stored, strict=True)
        ]
        found: list[tuple[ScopeNode, Period, dict[str, str]]] = []
        stale: list[_Stale] = []
        marked = cast("list[bytes | str | None]", marks)
        for (node, period), reply, mark in zip(pairs, replies, marked, strict=True):
            fields = {
                cast("str", text(k)): cast("str", text(v))
                for k, v in cast("Mapping[bytes | str, bytes | str]", reply).items()
            }
            if fields:
                found.append((node, period, fields))
            elif mark is not None:
                level = parse_enforcement(text(mark))
                stale.append(_Stale(f"{node.key()}:{period.value}", level))
        return found, stale, read_ceilings

    async def _read_ceilings(
        self, org: str, nodes: list[ScopeNode]
    ) -> Enforcement | None:
        """Read the ceilings of ``nodes`` in one pipeline and fold them.

        Args:
            org: The organization.
            nodes: The nodes whose enforcement ceiling floors the decision.

        Returns:
            The strictest ceiling, or ``None``.

        """
        async with self._redis.pipeline(transaction=False) as pipe:
            for node in nodes:
                _ = pipe.hget(self._ceiling_key(org, node), "ceiling")
            stored = cast("list[bytes | str | None]", await pipe.execute())
        return strictest_ceiling([
            (node, text(raw)) for node, raw in zip(nodes, stored, strict=True)
        ])

    async def _read_days(
        self, org: str, needed: dict[ScopeNode, set[date]]
    ) -> dict[tuple[ScopeNode, date], Counters]:
        """Read the daily counters of every needed (node, day) in one pipeline.

        Args:
            org: The organization.
            needed: The days to read per node.

        Returns:
            The counters of each (node, day); a missing hash reads as zeros.

        """
        pairs = [(node, day) for node, days in needed.items() for day in sorted(days)]
        if not pairs:
            return {}
        async with self._redis.pipeline(transaction=False) as pipe:
            for node, day in pairs:
                _ = pipe.hmget(self._counter_key(org, node, day), *COUNTER_FIELDS)
            replies = cast("list[object]", await pipe.execute())
        return {
            pair: self._counters(reply)
            for pair, reply in zip(pairs, replies, strict=True)
        }

    @staticmethod
    def _counters(reply: object) -> Counters:
        """Return the counters of one ``HMGET`` of ``COUNTER_FIELDS``.

        A missing field counts as 0.

        Args:
            reply: The ``HMGET`` reply.

        Returns:
            The counters.

        """
        values: list[int] = []
        for value in cast("list[bytes | str | None]", reply):
            digits = text(value)
            values.append(int(digits) if digits else 0)
        return Counters.from_reply(values)

    @override
    async def check_budget(self, scope: UsageScope) -> BudgetDecision:
        """Compare every scope node's windows with its limits; the most restrictive wins.

        A Redis or parse error fails open.

        Args:
            scope: The org, team, workspace and user making the call.

        Returns:
            The budget decision; ``binding`` names the deciding limit.

        """
        try:
            return await self._evaluate(scope)
        except Exception:
            self._logger.warning(
                "token budget check failed open", org_id=scope.org_id, exc_info=True
            )
            return BudgetDecision(
                allowed=True,
                reason=LEDGER_UNAVAILABLE_REASON,
                remaining_tokens=None,
                remaining_cost_usd=None,
            )

    async def _evaluate(self, scope: UsageScope) -> BudgetDecision:
        """Read the limits, the ceilings and the counters, and decide.

        The decision's enforcement is floored at the strictest ceiling on the scope's
        nodes and every team in ``team_ids``, after the deciding limit is chosen, so
        ``binding`` is unchanged.

        Args:
            scope: The org, team, workspace and user making the call.

        Returns:
            The budget decision.

        """
        org = scope.org_id
        read, stale, ceilings = await self._read_limits(
            org, scope_nodes(scope), ceiling_nodes(scope)
        )
        decision = await self._judge(org, read, stale)
        return floored(decision, strictest_ceiling(ceilings))

    async def _judge(
        self,
        org: str,
        read: list[tuple[ScopeNode, Period, dict[str, str]]],
        stale: list[_Stale],
    ) -> BudgetDecision:
        """Decide from the limits read and the counters they need.

        Args:
            org: The organization.
            read: The limits hashes found.
            stale: The marked limits whose hash is absent.

        Returns:
            The budget decision, before the ceiling.

        """
        now = self._clock()
        limits = parse_limits(read)
        worst = max(stale, key=lambda s: ENFORCEMENT_RANK[s.enforcement], default=None)
        if not limits:
            if worst is not None:
                return worst.decision()
            return BudgetDecision(
                allowed=True,
                reason="no_limit",
                remaining_tokens=None,
                remaining_cost_usd=None,
                enforcement=strictest_enforcement(read),
            )
        needed: dict[ScopeNode, set[date]] = {}
        for limit in limits:
            days = window_days(limit.period, limit.reset_day, now)
            needed.setdefault(limit.node, set()).update(days)
        counters = await self._read_days(org, needed)
        decision = decide([standing(limit, counters, now) for limit in limits])
        if worst is None or (
            not decision.allowed
            and ENFORCEMENT_RANK[decision.enforcement]
            >= ENFORCEMENT_RANK[worst.enforcement]
        ):
            return decision
        return worst.decision(decision)

    @override
    async def admit(self, scope: UsageScope) -> BudgetDecision:
        """Count one request against every scope node's per-minute quota.

        A node with no ``rpm`` is not counted. The call is refused when any node is over
        its quota (``quota_exceeded``, binding ``<level>:<id>:rpm``, the strictest
        enforcement among the nodes over); a Redis error fails open.

        Args:
            scope: The org, team, workspace and user making the query.

        Returns:
            The quota decision.

        """
        now = self._clock()
        org = scope.org_id
        nodes = scope_nodes(scope)
        keys: list[str] = []
        for node in nodes:
            keys += [self._limits_key(org, node, p) for p in _PERIODS]
            keys.append(self._rate_key(org, node, now))
        try:
            reply = cast(
                "list[bytes | str | int]",
                await self._admit_script(keys=keys, args=[_RATE_TTL_SECONDS]),
            )
        except Exception:
            self._logger.warning(
                "token request admit failed open", org_id=org, exc_info=True
            )
            return BudgetDecision(
                allowed=True,
                reason=LEDGER_UNAVAILABLE_REASON,
                remaining_tokens=None,
                remaining_cost_usd=None,
            )
        over: list[tuple[ScopeNode, Enforcement | None]] = []
        limited = False
        for i, node in enumerate(nodes):
            rpm, count, enforcement = reply[3 * i : 3 * i + 3]
            if int(rpm) > 0:
                limited = True
            if int(rpm) > 0 and int(count) > int(rpm):
                over.append((
                    node,
                    parse_enforcement(text(cast("bytes | str", enforcement))),
                ))
        if over:
            node, enforcement = max(over, key=lambda o: ENFORCEMENT_RANK[o[1]])
            refusal = BudgetDecision(
                allowed=False,
                reason=QUOTA_EXCEEDED_REASON,
                remaining_tokens=None,
                remaining_cost_usd=None,
                enforcement=enforcement,
                binding=f"{node.key()}:rpm",
            )
            return await self._floor_refusal(org, scope, refusal)
        return BudgetDecision(
            allowed=True,
            reason="within_quota" if limited else "no_limit",
            remaining_tokens=None,
            remaining_cost_usd=None,
        )

    async def _floor_refusal(
        self, org: str, scope: UsageScope, refusal: BudgetDecision
    ) -> BudgetDecision:
        """Floor a quota refusal at the scope's strictest ceiling.

        A Redis error leaves the refusal at its own level: the call is refused either
        way, and the policy still judges it at that level or stricter.

        Args:
            org: The organization.
            scope: The org, team, workspace and user making the query.
            refusal: The quota refusal.

        Returns:
            The floored refusal.

        """
        try:
            ceiling = await self._read_ceilings(org, ceiling_nodes(scope))
        except Exception:
            self._logger.warning(
                "token ceiling read failed; refusal unfloored", org_id=org, exc_info=True
            )
            return refusal
        return floored(refusal, ceiling)

    async def _reset_day(self, org: str, node: ScopeNode, period: Period) -> int:
        """Return the reset day stored on ``node``'s monthly limits hash (1 by default).

        Args:
            org: The organization.
            node: The scope node.
            period: The period being summed; only ``monthly`` has a reset day.

        Returns:
            The reset day, 1 to 28.

        """
        if period is not Period.MONTHLY:
            return 1
        stored = text(
            await self._redis.hget(self._limits_key(org, node, period), "reset_day")
        )
        return clamp_reset_day(int(stored)) if stored else 1

    @override
    async def usage(self, scope: UsageScope, period: Period) -> UsageSummary:
        """Return an approximate summary of ``scope``'s deepest node over ``period``.

        The summary carries the cost per basis and the bases a budget meters over the
        window (``UsageSummary.metered_cost_usd``); ``cost_usd`` is every basis summed,
        for reconciliation only. The node is the user's if the scope names one, else the
        workspace's, the team's or the org's; a monthly period starts on that node's
        stored reset day. The authoritative aggregate is the durable ledger's. A Redis
        error raises ``UNAVAILABLE``.

        Args:
            scope: The org, team, workspace and user to total.
            period: The window to total over.

        Returns:
            An approximate summary from the node's day counters.

        Raises:
            AppError: Token ledger counters unavailable.

        """
        node = scope_nodes(scope)[-1]
        try:
            reset_day = await self._reset_day(scope.org_id, node, period)
            days = window_days(period, reset_day, self._clock())
            counters = await self._read_days(scope.org_id, {node: set(days)})
        except Exception as exc:
            raise AppError(
                ErrorCode.UNAVAILABLE, "token ledger counters unavailable", cause=exc
            ) from exc
        total = sum((counters[node, day] for day in days), Counters())
        return UsageSummary(
            scope=scope,
            period=period,
            input_tokens=total.input_tokens,
            output_tokens=total.output_tokens,
            embed_tokens=total.embed_tokens,
            cost_usd=_dollars(sum(total.reported_micros.values())),
            cost_by_basis={
                basis.value: _dollars(micros)
                for basis, micros in total.reported_micros.items()
            },
            metered_bases=tuple(basis.value for basis in total.metered_bases),
        )


def _dollars(micros: int) -> Decimal:
    """Return ``micros`` micro-dollars as US dollars.

    Args:
        micros: The amount in micro-dollars.

    Returns:
        The amount in US dollars, quantized to the micro-dollar.

    """
    return (Decimal(micros) / MICROS).quantize(MICRO_DOLLAR)
