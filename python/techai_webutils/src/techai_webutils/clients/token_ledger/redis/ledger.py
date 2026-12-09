"""``RedisTokenLedger`` — the hot-path ``TokenLedger`` over the app's async Redis client.

Layout (``<prefix>`` is ``TokenLedgerConfig.redis_prefix``, ``token_ledger`` by default; a
scope with no workspace uses ``-``):

- **Counters** — a hash per scope and window, ``<prefix>:{org}:{workspace}:{window}``,
  with integer fields ``input_tokens``, ``output_tokens``, ``embed_tokens`` and
  ``cost_micro_usd``. ``{window}`` is the UTC month (``2026-10``) for a monthly ledger and
  the UTC day (``2026-10-09``) for a daily or rolling-30-day one (rolling sums the last 30
  daily hashes). Each hash expires at its window's end (a daily hash kept for rolling
  expires 30 days later).
- **Limits** — a hash ``<prefix>:limits:{org}:{workspace}`` with optional fields
  ``tokens`` (integer), ``cost_usd`` (decimal string) and ``enforcement`` (``shadow``,
  ``soft`` or ``hard``: the budget's own level, reported on the decision; missing or
  unknown is ``None``), written by the durable ledger's owner. A missing cap is no limit.
- **Usage stream** — ``TokenLedgerConfig.stream``; one entry per record with the fields
  ``org_id, team_id, workspace_id, user_id, model, operation`` (the ``CallKind``),
  ``input_tokens, output_tokens, embed_tokens, cost_usd`` (decimal string),
  ``pricing_version, trace_id, step`` (the pipeline step), ``latency_ms, cache_hit``
  (``1`` or ``0``), ``ts`` (RFC 3339 UTC), plus — only when set — ``pricing_model``,
  ``reason`` and ``binding`` (a refusal's), and the gateway's route as ``route_decider,
  route_reason, route_confidence, route_escalated`` (``1`` or ``0``), ``route_task_class,
  route_served_model``. It is trimmed with ``XADD MAXLEN ~``; the durable ledger drains
  it (at-least-once). A refused call (``record_refusal``) is a zero-token entry with
  ``operation=refusal``, model ``none``, its ``step``, ``reason`` and ``binding``; it
  touches no counter.

``record`` is one Lua script (counters + expiry + stream entry in one atomic round-trip;
redis-py runs it with ``EVALSHA`` and loads it on a cache miss). Because the script
touches a per-scope key and the shared stream, it needs a non-cluster Redis (or a cluster
where both hash to one slot). ``record`` and ``check_budget`` fail open (a Redis error or
an unparsable limits hash allows the call); the cost counter is the record's cost rounded
half-even to the micro-dollar, as ``cost_of`` rounds it; ``usage`` is an approximate
snapshot of the counters — the authoritative aggregate is the durable ledger behind a
consumer-supplied kind.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import TYPE_CHECKING, cast, final, override

from techai_webutils.core.errors.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.token_ledger import (
    LEDGER_UNAVAILABLE_REASON,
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
from techai_webutils.foundation.tokens.cost import MICRO_DOLLAR

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from redis.asyncio import Redis
    from redis.typing import EncodableT, FieldT

    from techai_webutils.clients.token_ledger.config import TokenLedgerConfig
    from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider

COUNTER_FIELDS = ("input_tokens", "output_tokens", "embed_tokens", "cost_micro_usd")
"""The integer fields of a counter hash, in the order the script increments and reads
them."""

_MICROS = Decimal(1_000_000)
"""Micro-dollars per dollar (the cost counter is an integer of micro-dollars)."""

_ROLLING_DAYS = 30
"""Days summed by a rolling-30-day ledger."""

_NO_WORKSPACE = "-"
"""Key segment for a scope without a workspace."""

RECORD_SCRIPT = """
redis.call('HINCRBY', KEYS[1], 'input_tokens', ARGV[3])
redis.call('HINCRBY', KEYS[1], 'output_tokens', ARGV[4])
redis.call('HINCRBY', KEYS[1], 'embed_tokens', ARGV[5])
redis.call('HINCRBY', KEYS[1], 'cost_micro_usd', ARGV[6])
redis.call('EXPIREAT', KEYS[1], ARGV[1])
local fields = {}
for i = 7, #ARGV do fields[#fields + 1] = ARGV[i] end
return redis.call('XADD', KEYS[2], 'MAXLEN', '~', ARGV[2], '*', unpack(fields))
"""
"""Atomically increment a scope's window counters, set their expiry and append the usage
entry."""


def _utcnow() -> datetime:
    """Return the current UTC time (the window clock; patched in tests).

    Returns:
        The current UTC time (the window clock; patched in tests).

    """
    return datetime.now(UTC)


def _text(value: bytes | str | None) -> str | None:
    """Decode a Redis reply value (bytes when ``decode_responses`` is off).

    Args:
        value: The reply value.

    Returns:
        A Redis reply value (bytes when ``decode_responses`` is off).

    """
    return value.decode() if isinstance(value, bytes) else value


def _rfc3339(ts: datetime) -> str:
    """Render ``ts`` in UTC as RFC 3339 with a ``Z`` suffix.

    Args:
        ts: The time.

    Returns:
        The RFC 3339 timestamp.

    """
    return ts.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _flag(*, value: bool) -> str:
    """Render a boolean as a stream field (``1`` or ``0``).

    Args:
        value: The flag.

    Returns:
        ``1`` when set, else ``0``.

    """
    return "1" if value else "0"


def stream_entry(usage: UsageRecord) -> dict[str, str]:
    """Return the usage stream entry's fields for ``usage``.

    The always-present fields first, then the optional ones (``pricing_model``,
    ``reason``, ``binding`` and the route's) only when set, to keep the stream small.

    Args:
        usage: One call's usage.

    Returns:
        The entry's field names and string values.

    """
    scope = usage.scope
    entry = {
        "org_id": scope.org_id,
        "team_id": scope.team_id or "",
        "workspace_id": scope.workspace_id or "",
        "user_id": scope.user_id or "",
        "model": usage.model,
        "operation": usage.operation,
        "input_tokens": str(usage.input_tokens),
        "output_tokens": str(usage.output_tokens),
        "embed_tokens": str(usage.embed_tokens),
        "cost_usd": str(usage.cost_usd),
        "pricing_version": usage.pricing_version,
        "trace_id": usage.trace_id,
        "step": usage.step,
        "latency_ms": str(usage.latency_ms),
        "cache_hit": _flag(value=usage.cache_hit),
        "ts": _rfc3339(usage.ts),
    }
    optional = {
        "pricing_model": usage.pricing_model,
        "reason": usage.reason,
        "binding": usage.binding,
    }
    if usage.route is not None:
        optional |= {
            "route_decider": usage.route.decider,
            "route_reason": usage.route.reason,
            "route_confidence": str(usage.route.confidence),
            "route_escalated": _flag(value=usage.route.escalated),
            "route_task_class": usage.route.task_class,
            "route_served_model": usage.route.served_model,
        }
    return entry | {key: value for key, value in optional.items() if value}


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
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        """Bind the client and config, register the record script and the failure counter.

        ``clock`` returns the current UTC time the budget window is read at (injected for
        tests).

        Args:
            redis: The Redis client.
            config: The key prefix, windows and limits.
            metrics: Where the failure counter is created.
            clock: Reads the current time.

        Raises:
            AppError: ``INVALID_INPUT`` when ``config.window`` is not a ``Period`` value
                (a plain string such as ``"rolling_30d"`` from YAML is accepted and
                coerced).

        """
        try:
            self._window = Period(config.window)
        except ValueError as exc:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                f"unknown token ledger window {config.window!r}",
                cause=exc,
            ) from exc
        self._redis = redis
        self._config = config
        self._clock = clock
        self._script = redis.register_script(RECORD_SCRIPT)
        self._logger = get_logger("token_ledger")
        self._failed: MetricCounter | None = None
        if metrics is not None:
            self._failed = metrics.counter(
                "token_ledger_record_failed_total",
                "Token usage records that failed to reach the ledger.",
                [],
            )

    @staticmethod
    def _workspace(scope: UsageScope) -> str:
        """Return the key segment for ``scope``'s workspace.

        Args:
            scope: Who the usage is billed to.

        Returns:
            The key segment for ``scope``'s workspace.

        """
        return scope.workspace_id or _NO_WORKSPACE

    def _counter_key(self, scope: UsageScope, window: str) -> str:
        """Return the counter hash key for ``scope`` and window id ``window``.

        Args:
            scope: Who the usage is billed to.
            window: The window's bucket.

        Returns:
            The counter hash key for ``scope`` and window id ``window``.

        """
        workspace = self._workspace(scope)
        return f"{self._config.redis_prefix}:{scope.org_id}:{workspace}:{window}"

    def _limits_key(self, scope: UsageScope) -> str:
        """Return the limits hash key for ``scope``.

        Args:
            scope: Who the usage is billed to.

        Returns:
            The limits hash key for ``scope``.

        """
        return (
            f"{self._config.redis_prefix}:limits:{scope.org_id}:{self._workspace(scope)}"
        )

    def _monthly(self) -> bool:
        """Return True when counters are kept per month (else per day).

        Returns:
            True when counters are kept per month (else per day).

        """
        return self._window == Period.MONTHLY

    def _bucket(self, ts: datetime) -> tuple[str, int]:
        """Return the window id ``ts`` falls in and that bucket's expiry (epoch seconds).

        Args:
            ts: The time.

        Returns:
            The window id ``ts`` falls in and that bucket's expiry.

        """
        utc = ts.astimezone(UTC)
        if self._monthly():
            days = monthrange(utc.year, utc.month)[1]
            start = datetime(utc.year, utc.month, 1, tzinfo=UTC)
            return utc.strftime("%Y-%m"), int((start + timedelta(days=days)).timestamp())
        day_end = datetime(utc.year, utc.month, utc.day, tzinfo=UTC) + timedelta(days=1)
        keep = (
            timedelta(days=_ROLLING_DAYS)
            if self._window == Period.ROLLING_30D
            else timedelta(0)
        )
        return utc.strftime("%Y-%m-%d"), int((day_end + keep).timestamp())

    def _window_keys(self, scope: UsageScope, now: datetime) -> list[str]:
        """Return the counter keys the current window sums (one, or 30 days for rolling).

        Args:
            scope: Who the usage is billed to.
            now: The current time.

        Returns:
            The counter keys the current window sums.

        """
        if self._window == Period.ROLLING_30D:
            return [
                self._counter_key(
                    scope, (now - timedelta(days=i)).astimezone(UTC).strftime("%Y-%m-%d")
                )
                for i in range(_ROLLING_DAYS)
            ]
        return [self._counter_key(scope, self._bucket(now)[0])]

    @override
    async def record(self, usage: UsageRecord) -> None:
        """Increment the window counters and append the usage in one script.

        It never raises.

        Args:
            usage: One call's tokens and cost.

        """
        window, expire_at = self._bucket(usage.ts)
        scope = usage.scope
        entry = stream_entry(usage)
        args: list[str | int] = [
            expire_at,
            self._config.stream_maxlen,
            usage.input_tokens,
            usage.output_tokens,
            usage.embed_tokens,
            int(
                usage.cost_usd.quantize(MICRO_DOLLAR, rounding=ROUND_HALF_EVEN) * _MICROS
            ),
        ]
        for key, value in entry.items():
            args += [key, value]
        try:
            await self._script(
                keys=[self._counter_key(scope, window), self._config.stream], args=args
            )
        except Exception:
            if self._failed is not None:
                self._failed.inc()
            self._logger.warning(
                "token usage record failed", org_id=scope.org_id, exc_info=True
            )

    @override
    async def record_refusal(
        self, scope: UsageScope, step: str, reason: str, binding: str
    ) -> None:
        """Append a zero-token ``refusal`` entry to the usage stream; never raises.

        It touches no counter: a refused call used nothing.

        Args:
            scope: Who the refused call was charged to.
            step: The pipeline step that was refused.
            reason: The machine reason (``budget_exhausted``, ``quota_exceeded``, …).
            binding: The limit that refused, ``<level>:<id>:<period>``.

        """
        entry = stream_entry(
            UsageRecord(
                scope=scope,
                model=REFUSAL_MODEL,
                operation=CallKind.REFUSAL,
                input_tokens=0,
                output_tokens=0,
                ts=self._clock(),
                step=step,
                reason=reason,
                binding=binding,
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

    async def _read(self, keys: list[str], limits_key: str | None) -> list[object]:
        """Read the counter hashes and the limits hash in one pipeline.

        The pipeline is not transactional.

        Args:
            keys: The counter hashes.
            limits_key: The limits hash; ``None`` reads none.

        Returns:
            The counter hashes.

        """
        async with self._redis.pipeline(transaction=False) as pipe:
            for key in keys:
                _ = pipe.hmget(key, *COUNTER_FIELDS)
            if limits_key is not None:
                _ = pipe.hgetall(limits_key)
            return await pipe.execute()

    @staticmethod
    def _sum(rows: list[object]) -> tuple[int, int, int, int]:
        """Sum counter rows (``HMGET`` replies) field by field.

        A missing field counts as 0.

        Args:
            rows: The ``HMGET`` replies.

        Returns:
            The field-wise totals.

        """
        totals = [0, 0, 0, 0]
        for row in rows:
            for i, value in enumerate(cast("list[bytes | str | None]", row)):
                text = _text(value)
                totals[i] += int(text) if text else 0
        return totals[0], totals[1], totals[2], totals[3]

    @override
    async def check_budget(self, scope: UsageScope) -> BudgetDecision:
        """Compare the window's counters with the scope's limits.

        A Redis or parse error fails open.

        Args:
            scope: The org, workspace and user making the call.

        Returns:
            The budget decision.

        """
        keys = self._window_keys(scope, self._clock())
        try:
            replies = await self._read(keys, self._limits_key(scope))
            return self._decide(replies)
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

    def _decide(self, replies: list[object]) -> BudgetDecision:
        """Return the budget decision for the counter rows.

        The trailing reply is the limits hash.

        Args:
            replies: The counters and limits read.

        Returns:
            The budget decision.

        A callee raises ``ValueError``: A counter or limit value is not a number (the
        caller fails open).

        A callee raises ``decimal.InvalidOperation``: ``cost_usd`` is not a decimal (the
        caller fails open).

        """
        input_tokens, output_tokens, embed_tokens, cost_micros = self._sum(replies[:-1])
        limits = {
            _text(cast("bytes | str", k)): _text(cast("bytes | str", v))
            for k, v in dict(cast("Mapping[object, object]", replies[-1])).items()
        }
        token_limit = limits.get("tokens")
        cost_limit = limits.get("cost_usd")
        enforcement = _enforcement(limits.get("enforcement"))
        if token_limit is None and cost_limit is None:
            return BudgetDecision(
                allowed=True,
                reason="no_limit",
                remaining_tokens=None,
                remaining_cost_usd=None,
                enforcement=enforcement,
            )
        remaining_tokens = None
        remaining_cost = None
        if token_limit is not None:
            remaining_tokens = max(
                int(token_limit) - (input_tokens + output_tokens + embed_tokens), 0
            )
        if cost_limit is not None:
            spent = Decimal(cost_micros) / _MICROS
            remaining_cost = max(Decimal(cost_limit) - spent, Decimal(0)).quantize(
                Decimal("0.000001")
            )
        exhausted = remaining_tokens == 0 or remaining_cost == 0
        return BudgetDecision(
            allowed=not exhausted,
            reason="budget_exhausted" if exhausted else "within_budget",
            remaining_tokens=remaining_tokens,
            remaining_cost_usd=remaining_cost,
            enforcement=enforcement,
        )

    @override
    async def usage(self, scope: UsageScope, period: Period) -> UsageSummary:
        """Return an approximate summary from the counters of the configured window.

        Only ``period == config.window`` is answerable from the hot-path counters; any
        other period raises ``INVALID_INPUT`` (the authoritative aggregate is the durable
        ledger's). A Redis error raises ``UNAVAILABLE``.

        Args:
            scope: The org, workspace and user to total.
            period: The window to total over.

        Returns:
            An approximate summary from the counters of the configured window.

        Raises:
            AppError: Redis token ledger keeps ``self._window`` counters; cannot answer
                ``period``; token ledger counters unavailable.

        """
        if period != self._window:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                f"redis token ledger keeps {self._window} counters; cannot answer "
                f"{period}",
            )
        try:
            replies = await self._read(self._window_keys(scope, self._clock()), None)
        except Exception as exc:
            raise AppError(
                ErrorCode.UNAVAILABLE, "token ledger counters unavailable", cause=exc
            ) from exc
        input_tokens, output_tokens, embed_tokens, cost_micros = self._sum(replies)
        return UsageSummary(
            scope=scope,
            period=period,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            embed_tokens=embed_tokens,
            cost_usd=(Decimal(cost_micros) / _MICROS).quantize(Decimal("0.000001")),
        )


def _enforcement(raw: str | None) -> Enforcement | None:
    """Return the budget's stored enforcement, or ``None`` when it is missing or unknown.

    Args:
        raw: The stored enforcement value.

    Returns:
        The budget's stored enforcement.

    """
    if raw is None:
        return None
    try:
        return Enforcement(raw)
    except ValueError:
        return None
