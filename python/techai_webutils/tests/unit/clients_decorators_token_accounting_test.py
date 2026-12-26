"""Unit tests for ``TokenAccountingProxy``: budget before the call, usage after it."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from techai_webutils.clients.decorators.token_accounting import (
    TokenAccountingOptions,
    TokenAccountingProxy,
)
from techai_webutils.core.errors import ErrorCode, QuotaExceededError
from techai_webutils.core.interfaces.embedding import EmbeddingProvider, EmbeddingResult
from techai_webutils.core.interfaces.llm import (
    LLMMessage,
    LLMProvider,
    LLMResponse,
    StreamUsage,
)
from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
from techai_webutils.core.interfaces.model_gateway import (
    RouteDecision,
    set_route_decision,
)
from techai_webutils.core.interfaces.semantic_cache import set_served_from_cache
from techai_webutils.core.interfaces.token_ledger import (
    LIMITS_STALE_REASON,
    BudgetDecision,
    CallKind,
    RouteRecord,
    TokenLedger,
    UsageRecord,
    UsageScope,
)
from techai_webutils.foundation.tokens.cost import ModelPrice, PriceBasis, PriceTable
from techai_webutils.foundation.tokens.policy import BudgetPolicy, Enforcement

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

_NOW = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
_SECOND_STREAM_MS = 500
_SCOPE = UsageScope(org_id="org-1", workspace_id="ws-1", user_id="u-1")
_PRICES = PriceTable(
    prices={
        "sonnet": ModelPrice(Decimal("0.003"), Decimal("0.015"), Decimal("0.0001")),
        "anthropic/haiku": ModelPrice(
            Decimal("0.001"),
            Decimal("0.005"),
            Decimal(0),
            basis=PriceBasis.SHADOW,
        ),
    },
    version="v1",
)
_MESSAGES = [LLMMessage(role="user", content="q")]
_OK = BudgetDecision(
    allowed=True, reason="within_budget", remaining_tokens=None, remaining_cost_usd=None
)
_SPENT = BudgetDecision(
    allowed=False,
    reason="budget_exhausted",
    remaining_tokens=0,
    remaining_cost_usd=Decimal(0),
)


def _ledger(decision: BudgetDecision | Exception = _OK) -> MagicMock:
    """Return a ledger whose ``check_budget`` answers ``decision`` (or raises it).

    Args:
        decision: The budget decision, or what the ledger raises.

    Returns:
        A ledger whose ``check_budget`` answers ``decision`` (or raises it).

    """
    ledger = MagicMock(spec=TokenLedger)
    if isinstance(decision, Exception):
        ledger.check_budget = AsyncMock(side_effect=decision)
    else:
        ledger.check_budget = AsyncMock(return_value=decision)
    ledger.record = AsyncMock()
    return ledger


def _llm() -> MagicMock:
    """Return a provider answering 10 in / 20 out on ``sonnet``.

    Returns:
        A provider answering 10 in / 20 out on ``sonnet``.

    """
    llm = MagicMock(spec=LLMProvider)
    llm.complete = AsyncMock(
        return_value=LLMResponse(
            content="a",
            model="sonnet",
            input_tokens=10,
            output_tokens=20,
            finish_reason="stop",
        )
    )
    return llm


def _proxy(
    inner: MagicMock,
    ledger: MagicMock,
    *,
    enforcement: Enforcement = Enforcement.HARD,
    scope: UsageScope | None = _SCOPE,
    timer: Callable[[], float] = lambda: 0.0,
) -> LLMProvider:
    """Wrap ``inner`` for the ``generate`` step with a fixed clock.

    Typed as the wrapped port.

    Args:
        inner: The wrapped client.
        ledger: The token ledger.
        enforcement: What an over-budget call does.
        scope: Who the usage is charged to.
        timer: The monotonic clock the call's latency is read from.

    Returns:
        The provider proxy.

    """
    proxy = TokenAccountingProxy(
        inner,
        options=TokenAccountingOptions(
            ledger=ledger,
            scope=lambda: scope,
            prices=_PRICES,
            policy=BudgetPolicy(enforcement=enforcement),
            step="generate",
            clock=lambda: _NOW,
            timer=timer,
        ),
    )
    return cast("LLMProvider", cast("object", proxy))


def _recorded(ledger: MagicMock) -> UsageRecord:
    """Return the one usage ``ledger`` recorded.

    Args:
        ledger: The token ledger.

    Returns:
        The one usage ``ledger`` recorded.

    """
    cast("MagicMock", cast("AsyncMock", ledger.record).assert_awaited_once)()
    return cast(
        "UsageRecord",
        cast("MagicMock", cast("AsyncMock", ledger.record).await_args).args[0],
    )


@pytest.mark.asyncio
async def test_rejects_before_calling_inner_when_over_budget_and_enforced() -> None:
    """Test that an exhausted, enforced budget rejects before any model call.

    **Why this test is important:**
      - A rejection after the call would still spend the tokens the budget exists to cap.

    **What it tests:**
      - ``QuotaExceededError`` (``RESOURCE_EXHAUSTED``) naming the org and the reason;
        with no binding limit named, the message names the organization
      - the inner provider is never called and nothing is recorded
    """
    inner, ledger = _llm(), _ledger(_SPENT)

    with pytest.raises(QuotaExceededError) as caught:
        _ = await _proxy(inner, ledger).complete(_MESSAGES)

    assert caught.value.code is ErrorCode.RESOURCE_EXHAUSTED
    assert caught.value.details == {"org_id": "org-1", "reason": "budget_exhausted"}
    assert caught.value.message == "AI budget exhausted for organization org-1"
    cast("MagicMock", cast("AsyncMock", inner.complete).assert_not_awaited)()
    cast("MagicMock", cast("AsyncMock", ledger.record).assert_not_awaited)()


@pytest.mark.asyncio
async def test_records_usage_after_success_from_llm_response() -> None:
    """Test that a served call records its usage and cost against the scope.

    **Why this test is important:**
      - The ledger is the source of budgets and chargeback; a wrong field mis-bills a
        tenant.

    **What it tests:**
      - the response is returned unchanged
      - exactly one ``UsageRecord`` with the scope, model, call kind, step, tokens, cost
        pricing version and price basis
    """
    inner, ledger = _llm(), _ledger()

    response = await _proxy(inner, ledger).complete(_MESSAGES)

    assert response.content == "a"
    assert _recorded(ledger) == UsageRecord(
        scope=_SCOPE,
        model="sonnet",
        operation="llm_complete",
        input_tokens=10,
        output_tokens=20,
        ts=_NOW,
        cost_usd=Decimal("0.000330"),
        pricing_version="v1",
        trace_id="",
        step="generate",
        price_basis="list",
    )


async def _items(*items: str | StreamUsage) -> AsyncIterator[str | StreamUsage]:
    """Yield ``items``.

    Args:
        *items: The chunks and usage to stream.

    Yields:
        ``items``.

    """
    for item in items:
        await asyncio.sleep(0)
        yield item


@pytest.mark.asyncio
async def test_records_stream_usage_from_terminal_stream_usage() -> None:
    """Test that a stream records the usage its terminal ``StreamUsage`` reports.

    **Why this test is important:**
      - The chat path streams; a stream that went unrecorded would be free.

    **What it tests:**
      - ``stream`` yields text only; ``stream_with_usage`` keeps the ``StreamUsage``
      - each records one usage with the streamed token counts once exhausted, as an
        ``llm_stream`` of step ``generate`` whose latency is the fake clock's delta
    """
    usage = StreamUsage(
        model="sonnet", input_tokens=4, output_tokens=6, finish_reason="stop"
    )
    inner, ledger = _llm(), _ledger()
    inner.stream_with_usage = AsyncMock(
        side_effect=lambda *_a, **_k: _items("he", "llo", usage)
    )
    ticks = iter([5.0, 5.012, 7.0, 7.5])
    proxy = _proxy(inner, ledger, timer=lambda: next(ticks))

    text = [item async for item in await proxy.stream(_MESSAGES)]
    record = _recorded(ledger)
    cast("MagicMock", cast("MagicMock", ledger.record).reset_mock)()
    full = [item async for item in await proxy.stream_with_usage(_MESSAGES)]

    assert text == ["he", "llo"]
    assert full == ["he", "llo", usage]
    assert (record.input_tokens, record.output_tokens, record.model) == (4, 6, "sonnet")
    assert (record.operation, record.step, record.latency_ms) == (
        "llm_stream",
        "generate",
        12,
    )
    assert _recorded(ledger).cost_usd == Decimal("0.000102")
    assert _recorded(ledger).latency_ms == _SECOND_STREAM_MS


@pytest.mark.asyncio
async def test_shadow_mode_serves_and_records_but_never_rejects() -> None:
    """Test that shadow enforcement serves an over-budget scope and counts it.

    **Why this test is important:**
      - Shadow is how a budget is dual-run before it is enforced; it must never block.

    **What it tests:**
      - an exhausted budget under ``SHADOW`` still calls the inner and records usage
      - ``ai_budget_would_exceed_total`` is incremented
    """
    inner, ledger = _llm(), _ledger(_SPENT)
    counters: dict[str, MagicMock] = {}
    metrics = MagicMock(spec=MetricsProvider)
    metrics.counter = MagicMock(
        side_effect=lambda name, *_a: counters.setdefault(
            name, MagicMock(spec=MetricCounter)
        )
    )
    proxy = cast(
        "LLMProvider",
        cast(
            "object",
            TokenAccountingProxy(
                inner,
                options=TokenAccountingOptions(
                    ledger=ledger,
                    scope=lambda: _SCOPE,
                    prices=_PRICES,
                    policy=BudgetPolicy(enforcement=Enforcement.SHADOW),
                    step="generate",
                    metrics=metrics,
                    clock=lambda: _NOW,
                ),
            ),
        ),
    )

    _ = await proxy.complete(_MESSAGES)

    cast("MagicMock", cast("AsyncMock", inner.complete).assert_awaited_once)()
    _ = _recorded(ledger)
    cast(
        "MagicMock",
        cast(
            "MagicMock", counters["ai_budget_would_exceed_total"].inc
        ).assert_called_once_with,
    )(1.0, org="org-1", outcome="served", reason="budget_exhausted")
    cast("MagicMock", cast("MagicMock", counters["ai_tokens_total"].inc).assert_any_call)(
        10, org="org-1", workspace="ws-1", model="sonnet", type="input"
    )


@pytest.mark.asyncio
async def test_fail_open_ledger_error_still_serves() -> None:
    """Test that a ledger outage never blocks a model call.

    **Why this test is important:**
      - The ledger guards spend; its outage must not become a product outage.

    **What it tests:**
      - ``check_budget`` raising under ``soft`` → the call is served and its usage still
        recorded
      - ``record`` raising → the response is still returned
    """
    inner, ledger = _llm(), _ledger(RuntimeError("redis down"))
    ledger.record = AsyncMock(side_effect=RuntimeError("redis down"))

    response = await _proxy(inner, ledger, enforcement=Enforcement.SOFT).complete(
        _MESSAGES
    )

    assert response.model == "sonnet"
    cast("MagicMock", cast("AsyncMock", inner.complete).assert_awaited_once)()


@pytest.mark.asyncio
async def test_no_scope_is_passthrough() -> None:
    """Test that a call outside any request is neither gated nor recorded.

    **Why this test is important:**
      - Boot-time and background calls have no tenant to charge; they must still work.

    **What it tests:**
      - with no scope the inner answers and the ledger is never consulted
      - non-model attributes pass through untouched
    """
    inner, ledger = _llm(), _ledger(_SPENT)
    inner.model_name = MagicMock(return_value="sonnet")
    proxy = _proxy(inner, ledger, scope=None)

    _ = await proxy.complete(_MESSAGES)

    assert proxy.model_name() == "sonnet"
    cast("MagicMock", cast("AsyncMock", ledger.check_budget).assert_not_awaited)()
    cast("MagicMock", cast("AsyncMock", ledger.record).assert_not_awaited)()


@pytest.mark.asyncio
async def test_cache_hit_records_one_zero_token_usage() -> None:
    """Test that an answer served from the semantic cache records one zero-cost usage.

    **Why this test is important:**
      - A cache hit must be visible in usage (hit rate per tenant) without billing the
        tokens of the answer it replayed.

    **What it tests:**
      - when the inner marks the call ``served_from_cache``, one usage is recorded with
        ``cache_hit=True`` on the plain step, zero tokens and zero cost
    """
    inner, ledger = _llm(), _ledger()
    response = cast("object", cast("MagicMock", inner.complete).return_value)

    async def cached(*_args: object, **_kwargs: object) -> LLMResponse:
        """Answer as a cache hit: mark the call served from cache.

        Args:
            *_args: Unused.
            **_kwargs: Unused.

        Returns:
            The cached response.

        """
        await asyncio.sleep(0)
        set_served_from_cache(value=True)
        return cast("LLMResponse", response)

    inner.complete = AsyncMock(side_effect=cached)

    _ = await _proxy(inner, ledger).complete(_MESSAGES)

    record = _recorded(ledger)
    assert (
        record.operation,
        record.step,
        record.cache_hit,
        record.input_tokens,
        record.output_tokens,
        record.cost_usd,
    ) == (
        "llm_complete",
        "generate",
        True,
        0,
        0,
        Decimal(0),
    )


@pytest.mark.asyncio
async def test_embedding_calls_record_embed_tokens_and_unpriced_models_record_zero() -> (
    None
):
    """Test that embeddings are charged by embedding tokens.

    An unpriced model costs zero.

    **Why this test is important:**
      - Embeddings are part of a tenant's spend; an unpriced model must be recorded (and
        counted for the operator), never fail the call.

    **What it tests:**
      - ``embed_batch`` records one usage with the summed ``embed_tokens``
      - an unpriced model records ``cost_usd=0`` with ``pricing_version="missing"``
    """
    inner, ledger = MagicMock(spec=EmbeddingProvider), _ledger()
    inner.embed_batch = AsyncMock(
        return_value=[
            EmbeddingResult(embedding=[0.0], model="titan", token_count=3),
            EmbeddingResult(embedding=[0.0], model="titan", token_count=4),
        ]
    )

    _ = await cast(
        "EmbeddingProvider", cast("object", _proxy(inner, ledger))
    ).embed_batch(["a", "b"])

    record = _recorded(ledger)
    assert (
        record.model,
        record.operation,
        record.embed_tokens,
        record.cost_usd,
        record.pricing_version,
    ) == (
        "titan",
        "embed",
        7,
        Decimal(0),
        "missing",
    )


@pytest.mark.asyncio
async def test_hard_ledger_error_rejects_before_inner() -> None:
    """Test that hard enforcement fails closed when the ledger can't answer.

    **Why this test is important:**
      - Under a hard cap a ledger outage must not become free, unlimited spend.

    **What it tests:**
      - a raising ``check_budget`` under ``HARD`` raises ``QuotaExceededError`` with
        reason ``ledger_error_fail_closed``; the inner is never called
      - the same failure under ``SOFT`` serves
    """
    inner = _llm()

    with pytest.raises(QuotaExceededError) as caught:
        _ = await _proxy(inner, _ledger(RuntimeError("down"))).complete(_MESSAGES)
    cast("MagicMock", cast("AsyncMock", inner.complete).assert_not_awaited)()
    _ = await _proxy(
        inner, _ledger(RuntimeError("down")), enforcement=Enforcement.SOFT
    ).complete(_MESSAGES)

    assert caught.value.details["reason"] == "ledger_error_fail_closed"
    cast("MagicMock", cast("AsyncMock", inner.complete).assert_awaited_once)()


@pytest.mark.asyncio
async def test_per_budget_enforces_the_budget_level_under_a_shadow_policy() -> None:
    """Test that a ``soft`` budget refuses only when the policy opts into ``per_budget``.

    **Why this test is important:**
      - An admin's ``soft`` budget must hold while the deployment stays ``shadow``, but a
        deployment that has not opted in must keep serving exactly as before.

    **What it tests:**
      - a ``SHADOW`` policy serves an exhausted budget stored as ``soft``
      - the same policy with ``per_budget=True`` raises ``QuotaExceededError`` before the
        inner call, records no usage, and records the refusal with enforcement ``soft``
      - under ``per_budget=True`` a decision a ceiling capped to ``shadow`` is served
    """
    soft_spent = dataclasses.replace(_SPENT, enforcement=Enforcement.SOFT)

    def wrap(inner: MagicMock, ledger: MagicMock, *, per_budget: bool) -> LLMProvider:
        """Build the accounting proxy under a shadow policy.

        Args:
            inner: The wrapped client.
            ledger: The token ledger.
            per_budget: Whether each budget sets its own level.

        Returns:
            The proxy.

        """
        policy = BudgetPolicy(enforcement=Enforcement.SHADOW, per_budget=per_budget)
        proxy = TokenAccountingProxy(
            inner,
            options=TokenAccountingOptions(
                ledger=ledger,
                scope=lambda: _SCOPE,
                prices=_PRICES,
                policy=policy,
                step="generate",
                clock=lambda: _NOW,
            ),
        )
        return cast("LLMProvider", cast("object", proxy))

    served_inner, served_ledger = _llm(), _ledger(soft_spent)
    _ = await wrap(served_inner, served_ledger, per_budget=False).complete(_MESSAGES)
    refused_inner, refused_ledger = _llm(), _ledger(soft_spent)
    with pytest.raises(QuotaExceededError):
        _ = await wrap(refused_inner, refused_ledger, per_budget=True).complete(_MESSAGES)
    capped = dataclasses.replace(_SPENT, enforcement=Enforcement.SHADOW)
    capped_inner = _llm()
    _ = await wrap(capped_inner, _ledger(capped), per_budget=True).complete(_MESSAGES)

    cast("MagicMock", cast("AsyncMock", served_inner.complete).assert_awaited_once)()
    cast("MagicMock", cast("AsyncMock", refused_inner.complete).assert_not_awaited)()
    cast("MagicMock", cast("AsyncMock", refused_ledger.record).assert_not_awaited)()
    cast(
        "MagicMock",
        cast("AsyncMock", refused_ledger.record_refusal).assert_awaited_once_with,
    )(_SCOPE, "generate", "budget_exhausted", "", Enforcement.SOFT)
    cast("MagicMock", cast("AsyncMock", capped_inner.complete).assert_awaited_once)()


@pytest.mark.asyncio
async def test_hard_refusal_is_counted_and_recorded_before_it_raises() -> None:
    """Test that a refused call is counted and recorded as a refusal, then raised.

    **Why this test is important:**
      - A refusal that is neither counted nor recorded is invisible: the FinOps refusal
        panel reads zero and the durable ledger never learns the call was refused.

    **What it tests:**
      - ``ai_budget_would_exceed_total`` rises by 1 with ``outcome="refused"`` and the
        reason, and ``QuotaExceededError`` is raised
      - ``record_refusal`` is awaited once with the scope, step, reason, binding and the
        level that refused: the policy's ``hard``, though the budget stores none
      - a ``record_refusal`` that raises changes neither the count nor the error
      - the error names the exhausted scope and period, not the org: a workspace cap
        that read "budget exhausted for organization" sent admins to the wrong budget
    """
    inner = _llm()
    decision = dataclasses.replace(_SPENT, binding="workspace:ws-1:monthly")
    ledger = _ledger(decision)
    ledger.record_refusal = AsyncMock(side_effect=RuntimeError("redis down"))
    counters: dict[str, MagicMock] = {}
    metrics = MagicMock(spec=MetricsProvider)
    metrics.counter = MagicMock(
        side_effect=lambda name, *_a: counters.setdefault(
            name, MagicMock(spec=MetricCounter)
        )
    )
    proxy = TokenAccountingProxy(
        inner,
        options=TokenAccountingOptions(
            ledger=ledger,
            scope=lambda: _SCOPE,
            prices=_PRICES,
            policy=BudgetPolicy(enforcement=Enforcement.HARD),
            step="generate",
            metrics=metrics,
            clock=lambda: _NOW,
        ),
    )

    with pytest.raises(QuotaExceededError) as caught:
        _ = await cast("LLMProvider", cast("object", proxy)).complete(_MESSAGES)

    assert caught.value.message == "AI budget exhausted for workspace ws-1 (monthly)"

    cast(
        "MagicMock",
        cast(
            "MagicMock", counters["ai_budget_would_exceed_total"].inc
        ).assert_called_once_with,
    )(1.0, org="org-1", outcome="refused", reason="budget_exhausted")
    cast("MagicMock", cast("AsyncMock", ledger.record_refusal).assert_awaited_once_with)(
        _SCOPE, "generate", "budget_exhausted", "workspace:ws-1:monthly", Enforcement.HARD
    )
    cast("MagicMock", cast("AsyncMock", inner.complete).assert_not_awaited)()


@pytest.mark.asyncio
async def test_gateway_route_is_recorded_and_the_catalog_id_prices_the_call() -> None:
    """Test that a gateway-served call records its route and is priced by catalog id.

    **Why this test is important:**
      - One endpoint model can serve several catalog ids; pricing by the endpoint model
        would bill a Haiku-routed call at the stand-in's price.

    **What it tests:**
      - the route decision the gateway left becomes ``UsageRecord.route`` with its
        decider, reason, confidence, escalation, task class, served model and the
        commit of the stored policy it was planned under
      - the cost uses the price of the catalog id (``pricing_model``), not ``model``
      - a decision left by an earlier call is not attributed to a call no gateway served
      - the record's ``price_basis`` is the basis of the price that costed the call:
        ``shadow`` for the catalog id, ``list`` for a plain call
    """
    inner, ledger = _llm(), _ledger()

    async def routed(*_args: object, **_kwargs: object) -> LLMResponse:
        """Answer as a gateway: leave a fresh route decision.

        Args:
            *_args: Unused.
            **_kwargs: Unused.

        Returns:
            The completion.

        """
        await asyncio.sleep(0)
        set_route_decision(
            RouteDecision(
                route="synthesis",
                confidence=0.8,
                model_id="anthropic/haiku",
                reason="classified",
                decider="overlord",
                escalated=True,
                policy_commit="c0ffee",
            )
        )
        return LLMResponse(
            content="a",
            model="sonnet",
            input_tokens=10,
            output_tokens=20,
            finish_reason="stop",
        )

    inner.complete = AsyncMock(side_effect=routed)
    proxy = _proxy(inner, ledger)

    _ = await proxy.complete(_MESSAGES)

    record = _recorded(ledger)
    assert record.route == RouteRecord(
        decider="overlord",
        reason="classified",
        confidence=0.8,
        escalated=True,
        task_class="synthesis",
        served_model="anthropic/haiku",
        policy_commit="c0ffee",
    )
    assert (record.model, record.pricing_model) == ("sonnet", "anthropic/haiku")
    assert record.cost_usd == Decimal("0.000110")
    assert record.price_basis == "shadow"

    plain, plain_ledger = _llm(), _ledger()
    _ = await _proxy(plain, plain_ledger).complete(_MESSAGES)
    assert _recorded(plain_ledger).route is None
    assert not _recorded(plain_ledger).pricing_model
    assert _recorded(plain_ledger).price_basis == "list"


def test_call_kind_values_are_the_stream_operation_names() -> None:
    """Test that the call kinds are the operation names the durable ledger accepts.

    **Why this test is important:**
      - A stream consumer validates ``operation`` against these exact strings.

    **What it tests:**
      - each ``CallKind`` value
    """
    assert [kind.value for kind in CallKind] == [
        "llm_complete",
        "llm_stream",
        "embed",
        "refusal",
    ]


@pytest.mark.asyncio
async def test_a_refusal_carries_the_binding_and_the_reset_it_was_given() -> None:
    """Test that the error names the budget that refused and, when it has one, its reset.

    **Why this test is important:**
      - The binding and reset are decided in the ledger; dropping them at the raise
        leaves every caller with a refusal that names neither.

    **What it tests:**
      - a refusal by a monthly workspace budget carries ``binding`` and ``resets_at``
        (RFC 3339 UTC, ``Z``) in the error's details; the message and reason are unchanged
      - a refusal by a rolling-30-day team budget carries its binding and no reset
    """
    monthly = dataclasses.replace(
        _SPENT,
        binding="workspace:ws-1:monthly",
        resets_at=datetime(2026, 11, 1, tzinfo=UTC),
    )
    rolling = dataclasses.replace(_SPENT, binding="team:t1:rolling_30d")

    async def refused(decision: BudgetDecision) -> QuotaExceededError:
        """Make a call the ledger refuses with ``decision`` and return the error.

        Args:
            decision: The ledger's refusal.

        Returns:
            The raised error.

        """
        proxy = _proxy(_llm(), _ledger(decision))
        with pytest.raises(QuotaExceededError) as caught:
            _ = await proxy.complete(_MESSAGES)
        return caught.value

    first, second = await refused(monthly), await refused(rolling)

    assert first.details == {
        "org_id": "org-1",
        "reason": "budget_exhausted",
        "binding": "workspace:ws-1:monthly",
        "resets_at": "2026-11-01T00:00:00Z",
    }
    assert second.details["binding"] == "team:t1:rolling_30d"
    assert "resets_at" not in second.details


@pytest.mark.asyncio
async def test_a_stale_hard_budget_is_refused_and_counted_apart_from_exhaustion() -> None:
    """Test that a stale hard budget refuses with its own error, count and reason.

    **Why this test is important:**
      - "Limits not refreshed" and "budget spent" send an operator to different places
        (the limits refresher versus the budget's owner); folding one into the other
        hides a stopped refresher behind the spend dashboards.

    **What it tests:**
      - the call is refused before the inner call with reason ``limits_stale``, the
        marked binding, and no ``resets_at`` (nothing resets a stale limit)
      - the message says the limits were not refreshed for that scope
      - ``ai_budget_limits_stale_total`` rises with ``outcome="refused"`` and
        ``ai_budget_would_exceed_total`` does not; a soft stale budget is served and
        counted ``served``
    """
    inner = _llm()
    stale = BudgetDecision(
        allowed=False,
        reason=LIMITS_STALE_REASON,
        remaining_tokens=None,
        remaining_cost_usd=None,
        enforcement=Enforcement.HARD,
        binding="workspace:ws-1:monthly",
    )
    counters: dict[str, MagicMock] = {}
    metrics = MagicMock(spec=MetricsProvider)
    metrics.counter = MagicMock(
        side_effect=lambda name, *_a: counters.setdefault(
            name, MagicMock(spec=MetricCounter)
        )
    )

    def proxy_for(decision: BudgetDecision, level: Enforcement) -> LLMProvider:
        options = TokenAccountingOptions(
            ledger=_ledger(decision),
            scope=lambda: _SCOPE,
            prices=_PRICES,
            policy=BudgetPolicy(enforcement=level, per_budget=True),
            step="generate",
            metrics=metrics,
            clock=lambda: _NOW,
        )
        return cast(
            "LLMProvider", cast("object", TokenAccountingProxy(inner, options=options))
        )

    with pytest.raises(QuotaExceededError) as caught:
        _ = await proxy_for(stale, Enforcement.SHADOW).complete(_MESSAGES)
    soft = dataclasses.replace(stale, enforcement=Enforcement.SOFT)
    _ = await proxy_for(soft, Enforcement.HARD).complete(_MESSAGES)

    assert (
        caught.value.message
        == "AI budget limits not refreshed for workspace ws-1 (monthly)"
    )
    assert caught.value.details["reason"] == LIMITS_STALE_REASON
    assert caught.value.details["binding"] == "workspace:ws-1:monthly"
    assert "resets_at" not in caught.value.details
    inc = cast("MagicMock", counters["ai_budget_limits_stale_total"].inc)
    assert [c.kwargs["outcome"] for c in inc.call_args_list] == ["refused", "served"]
    assert (
        "ai_budget_would_exceed_total" not in counters
        or not cast("MagicMock", counters["ai_budget_would_exceed_total"].inc).called
    )


@pytest.mark.asyncio
async def test_cost_metric_carries_the_price_basis_the_ledger_records() -> None:
    """Test that ``ai_cost_usd_total`` is labelled with the call's price basis.

    **Why this test is important:**
      - Budgets meter billed spend (list plus contract) when there is any, else shadow;
        a dashboard that sums the cost counter without a basis adds notional shadow
        spend to money owed.

    **What it tests:**
      - the counter is registered with ``price_basis`` beside org, workspace and model
      - a list-priced call is counted under ``price_basis="list"``, a shadow-priced one
        under ``"shadow"``, an unpriced one under ``"list"`` (as the ledger counts it)
      - ``ai_tokens_total`` keeps its labels: tokens carry no price
    """
    counters: dict[str, MagicMock] = {}
    registered: dict[str, list[str]] = {}

    def counter(name: str, _help: str, labels: list[str]) -> MagicMock:
        """Register and return the mock counter ``name``.

        Args:
            name: The counter.
            _help: Unused.
            labels: The counter's label names.

        Returns:
            The mock counter.

        """
        registered[name] = labels
        return counters.setdefault(name, MagicMock(spec=MetricCounter))

    metrics = MagicMock(spec=MetricsProvider)
    metrics.counter = MagicMock(side_effect=counter)
    inner = _llm()
    inner.complete = AsyncMock(
        side_effect=[
            LLMResponse(
                content="a",
                model=model,
                input_tokens=10,
                output_tokens=20,
                finish_reason="stop",
            )
            for model in ("sonnet", "anthropic/haiku", "unpriced")
        ]
    )
    proxy = cast(
        "LLMProvider",
        cast(
            "object",
            TokenAccountingProxy(
                inner,
                options=TokenAccountingOptions(
                    ledger=_ledger(),
                    scope=lambda: _SCOPE,
                    prices=_PRICES,
                    policy=BudgetPolicy(enforcement=Enforcement.HARD),
                    step="generate",
                    metrics=metrics,
                    clock=lambda: _NOW,
                ),
            ),
        ),
    )

    for _ in range(3):
        _ = await proxy.complete(_MESSAGES)

    assert registered["ai_cost_usd_total"] == [
        "org",
        "workspace",
        "model",
        "price_basis",
    ]
    assert registered["ai_tokens_total"] == ["org", "workspace", "model", "type"]
    cost = cast("MagicMock", counters["ai_cost_usd_total"].inc)
    assert [
        (c.kwargs["model"], c.kwargs["price_basis"]) for c in cost.call_args_list
    ] == [
        ("sonnet", "list"),
        ("anthropic/haiku", "shadow"),
        ("unpriced", "list"),
    ]
    tokens = cast("MagicMock", counters["ai_tokens_total"].inc)
    assert all("price_basis" not in c.kwargs for c in tokens.call_args_list)
