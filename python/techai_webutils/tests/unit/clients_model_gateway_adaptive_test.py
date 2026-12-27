"""Unit tests for the routed gateway's adaptive execution: stickiness and the post-check.

Each test boots a ``RoutedGateway`` from config with the Overlord planner over a mocked
transport, the ``redis`` plan cache over a mocked KE ``Cache``, and a mocked
``RouteChecker``; providers are the stub, which echoes the last user message.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast, final
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from techai_webutils.clients.llm.stub import StubLlmProvider
from techai_webutils.clients.model_gateway import RoutedConfig
from techai_webutils.clients.model_gateway.routed import RoutedGateway
from techai_webutils.clients.model_gateway.routed.dependencies import (
    RoutedGatewayConfigDependencies,
)
from techai_webutils.core.errors import AppError, ErrorCode, UnavailableError
from techai_webutils.core.interfaces.cache import Cache
from techai_webutils.core.interfaces.llm import LLMMessage, LLMProvider
from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
from techai_webutils.core.interfaces.model_gateway import (
    RouteContext,
    current_route_decision,
)
from techai_webutils.core.interfaces.routing import RouteChecker, RouteTransport
from techai_webutils.core.types.routing import CheckVerdict, RoutingPlan, StickyPlan

if TYPE_CHECKING:
    from collections.abc import Callable

    from techai_webutils.core.types.llm import LlmConfig

_MESSAGES = [LLMMessage(role="user", content="what is the refund window")]
"""A one-turn conversation; the stub answers it with its own text."""

_CHECK_BOUND_S = 5.0
"""The most a checked call may take in a test before it is treated as a hang."""

_DRAFT_TEXT = "the refund window is ninety days for zebra accounts"
"""A distinctive user message; the stub echoes it as the draft, so a log of it shows."""

_OVERLORD = {
    "kind": "overlord",
    "overlord": {"target": "overlord:8097", "timeout_ms": 500, "service_token": "tok"},
}
"""The planner block that routes through the (mocked) Overlord transport."""

_STORED = StickyPlan(
    route="generate", endpoints=("anthropic/haiku@use1",), decider="overlord"
)
"""A conversation's stored plan: Haiku only."""


@dataclass(frozen=True, kw_only=True)
class _Setup:
    """How one ``_Adaptive`` gateway is configured."""

    ctx: RouteContext
    """The routing context every call carries."""
    escalation: dict[str, object] | None = None
    """The escalation block (off when ``None``)."""
    remote: RoutingPlan | None = None
    """The plan the Overlord transport answers (Sonnet first by default)."""
    factory: Callable[[LlmConfig], LLMProvider] | None = None
    """Builds each provider (the stub by default)."""
    policies: dict[str, object] | None = None
    """Tenant → routing policy, for the ``config`` policy store (none by default)."""


@final
class _Adaptive:
    """A routed gateway with escalation, a plan cache and a checker over mocks."""

    def __init__(
        self,
        catalog_raw: dict[str, object],
        routes_raw: dict[str, object],
        setup: _Setup,
    ) -> None:
        """Build the gateway, its mocked cache, transport, checker and metrics.

        Args:
            catalog_raw: A catalog: Sonnet (two regions), Haiku.
            routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).
            setup: The context, escalation block, Overlord plan and provider factory.

        """
        ctx, remote, factory = setup.ctx, setup.remote, setup.factory
        cache = cast("MagicMock", create_autospec(Cache, instance=True))
        self.cache_get: AsyncMock = cast("AsyncMock", cache.get)
        self.cache_get.return_value = None
        self.cache_set: AsyncMock = cast("AsyncMock", cache.set)
        self.transport: MagicMock = MagicMock(spec=RouteTransport)
        self.route_rpc: AsyncMock = AsyncMock(
            return_value=remote
            or RoutingPlan(
                task_class="generate",
                model_id="anthropic/sonnet",
                fallback_model_ids=("anthropic/haiku",),
                confidence=0.9,
            )
        )
        self.transport.route = self.route_rpc
        checker = cast("MagicMock", create_autospec(RouteChecker, instance=True))
        self.check: AsyncMock = cast("AsyncMock", checker.check)
        self.check.return_value = CheckVerdict(ok=True)
        counter = cast("MagicMock", create_autospec(MetricCounter, instance=True))
        self.inc: MagicMock = cast("MagicMock", counter.inc)
        metrics = cast("MagicMock", create_autospec(MetricsProvider, instance=True))
        cast("MagicMock", metrics.counter).return_value = counter
        self.gateway: RoutedGateway = RoutedGateway.from_config(
            RoutedConfig(
                catalog=catalog_raw,
                routes=routes_raw,
                planner=_OVERLORD,
                plan_cache={"kind": "redis"},
                escalation=setup.escalation or {},
                policy_store={"kind": "config", "policies": setup.policies or {}},
            ),
            RoutedGatewayConfigDependencies(
                provider_factory=factory or (lambda llm: StubLlmProvider(llm.model)),
                context_provider=lambda: ctx,
                priced_ids=None,
                planner_deps={"transport": self.transport},
                cache=cast("Cache", cache),
                checker=cast("RouteChecker", checker),
                metrics=cast("MetricsProvider", metrics),
            ),
        )

    def store(self, plan: StickyPlan) -> None:
        """Make the cache answer ``plan`` for every plan key (no generation set).

        Args:
            plan: The stored plan.

        """

        def get(key: str) -> bytes | None:
            return None if key.startswith("routed:plangen:") else plan.to_json()

        self.cache_get.side_effect = get

    def stored_keys(self) -> list[str]:
        """Return the keys the cache was written under, in order.

        Returns:
            Each ``Cache.set`` call's key.

        """
        return [cast("str", c.args[0]) for c in self.cache_set.await_args_list]


_CONVERSATION = RouteContext(tenant_id="org-1", step="generate", conversation_id="conv-1")
"""A generate call inside a conversation (eligible for a sticky plan)."""

_PLAIN = RouteContext(tenant_id="org-1", step="generate")
"""A generate call outside any conversation."""

_CHECKED: dict[str, object] = {"enabled": True, "check": "overlord", "max_escalations": 1}
"""Escalation on with the Overlord post-check and one step."""


@pytest.mark.asyncio
async def test_cache_hit_skips_route_rpc(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a conversation's stored plan serves its next turn without planning.

    **Why this test is important:**
      - Stickiness exists to skip the Overlord round trip on every turn after the
        first; a hit that still called it would add the cost and keep none of the gain.

    **What it tests:**
      - with a stored Haiku plan, ``complete`` serves Haiku without a ``Route`` RPC
      - the decision is marked ``sticky`` with reason ``sticky``
      - the lookup is counted ``result=hit``

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    rig = _Adaptive(catalog_raw, routes_raw, _Setup(ctx=_CONVERSATION))
    rig.store(_STORED)

    response = await rig.gateway.complete(_MESSAGES)
    decision = current_route_decision()

    rig.route_rpc.assert_not_awaited()
    assert response.model == "haiku-use1"
    assert decision is not None
    assert (decision.sticky, decision.reason) == (True, "sticky")
    rig.inc.assert_any_call(result="hit")


@pytest.mark.asyncio
async def test_no_conversation_id_means_no_stickiness(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a call outside a conversation neither reads nor writes the cache.

    **Why this test is important:**
      - Without a conversation there is nothing to stick to; caching such a call would
        key unrelated requests together.

    **What it tests:**
      - with no ``conversation_id`` the cache is never read or written and the Overlord
        plans the call

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    rig = _Adaptive(catalog_raw, routes_raw, _Setup(ctx=_PLAIN))

    _ = await rig.gateway.complete(_MESSAGES)

    rig.cache_get.assert_not_awaited()
    rig.cache_set.assert_not_awaited()
    rig.route_rpc.assert_awaited_once()


@pytest.mark.asyncio
async def test_teacher_pending_plan_is_not_cached(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a provisional plan is served but never stored.

    **Why this test is important:**
      - A ``teacher_pending`` plan is a guess the teacher may overturn; storing it would
        pin the conversation to the guess for the whole TTL.

    **What it tests:**
      - a fresh plan is stored under the conversation's ``routed:plan:`` key
      - a ``teacher_pending`` plan is served, not stored, and counted
        ``skipped_provisional``

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    fresh = _Adaptive(catalog_raw, routes_raw, _Setup(ctx=_CONVERSATION))
    pending = _Adaptive(
        catalog_raw,
        routes_raw,
        _Setup(
            ctx=_CONVERSATION,
            remote=RoutingPlan(
                task_class="generate", model_id="anthropic/haiku", teacher_pending=True
            ),
        ),
    )

    _ = await fresh.gateway.complete(_MESSAGES)
    response = await pending.gateway.complete(_MESSAGES)

    assert fresh.stored_keys()[0].startswith("routed:plan:org-1::conv-1:generate:")
    assert response.model == "haiku-use1"
    pending.cache_set.assert_not_awaited()
    pending.inc.assert_any_call(result="skipped_provisional")


@pytest.mark.asyncio
async def test_breaker_open_invalidates_sticky_plan(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a failing planned endpoint invalidates the org's sticky plans.

    **Why this test is important:**
      - A stored plan names its endpoints; once one fails, every conversation stuck to
        it must re-plan rather than keep failing over on each turn.

    **What it tests:**
      - when Sonnet's first endpoint fails and the call fails over to its second, the
        org's generation is moved
        (a write to ``routed:plangen:org-1``) and counted ``result=invalidated``

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """

    def factory(llm: LlmConfig) -> LLMProvider:
        """Build a provider whose ``sonnet-use1`` endpoint is down and the rest answer.

        Args:
            llm: The endpoint's LLM config.

        Returns:
            The endpoint's provider.

        """
        if llm.model == "sonnet-use1":
            failing = MagicMock(spec=LLMProvider)
            failing.complete = AsyncMock(side_effect=UnavailableError("down"))
            return cast("LLMProvider", failing)
        return StubLlmProvider(llm.model)

    rig = _Adaptive(catalog_raw, routes_raw, _Setup(ctx=_CONVERSATION, factory=factory))

    response = await rig.gateway.complete(_MESSAGES)

    assert response.model == "sonnet-usw2"
    assert "routed:plangen:org-1" in rig.stored_keys()
    rig.inc.assert_any_call(result="invalidated")


@pytest.mark.asyncio
async def test_check_rejection_reruns_once_on_next_candidate(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a rejected draft is re-run once on the next endpoint, then sent.

    **Why this test is important:**
      - The post-check is the second chance a weak draft gets; re-running it more than
        once would multiply the cost of one bad answer.

    **What it tests:**
      - the checker rejects Sonnet's draft, the call re-runs on the next planned
        endpoint and that answer is returned unchecked (one check in all)
      - the decision records ``check_verdict=rejected``, ``escalated`` and the reason
        ``check_rejected``

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    rig = _Adaptive(catalog_raw, routes_raw, _Setup(ctx=_PLAIN, escalation=_CHECKED))
    rig.check.return_value = CheckVerdict(ok=False, reason="unsupported claim")

    response = await rig.gateway.complete(_MESSAGES)
    decision = current_route_decision()

    rig.check.assert_awaited_once()
    assert response.model != "sonnet-use1"
    assert decision is not None
    assert (decision.check_verdict, decision.escalated) == ("rejected", True)
    assert decision.escalation_reason == "check_rejected"


@pytest.mark.asyncio
async def test_generate_stream_checked_only_under_buffered_policy(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a stream is checked only when the policy buffers it.

    **Why this test is important:**
      - Checking a stream means holding every token until the check returns; under
        ``passthrough`` that latency must never be added.

    **What it tests:**
      - under ``passthrough`` the stream is served and the checker is never called
      - under ``buffered`` the checker sees the whole draft once and the same text is
        streamed

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    passthrough = _Adaptive(
        catalog_raw, routes_raw, _Setup(ctx=_PLAIN, escalation=_CHECKED)
    )
    buffered = _Adaptive(
        catalog_raw,
        routes_raw,
        _Setup(ctx=_PLAIN, escalation={**_CHECKED, "stream_policy": "buffered"}),
    )

    passed = "".join([t async for t in await passthrough.gateway.stream(_MESSAGES)])
    held = "".join([t async for t in await buffered.gateway.stream(_MESSAGES)])

    passthrough.check.assert_not_awaited()
    buffered.check.assert_awaited_once()
    draft = cast("str", buffered.check.await_args_list[0].args[2])
    assert draft.strip() == held.strip() == passed.strip()


@pytest.mark.asyncio
async def test_check_timeout_sends_draft_and_counts(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a slow checker never holds the answer back.

    **Why this test is important:**
      - The check is advisory; an Overlord that hangs must cost at most its timeout,
        never the answer.

    **What it tests:**
      - a checker slower than ``check_timeout_ms`` is abandoned and Sonnet's draft is
        returned
      - the decision records ``check_verdict=skipped`` and the verdict is counted

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    rig = _Adaptive(
        catalog_raw,
        routes_raw,
        _Setup(ctx=_PLAIN, escalation={**_CHECKED, "check_timeout_ms": 10}),
    )

    async def slow(*_args: object) -> CheckVerdict:
        """Answer the check only after a second, past its timeout.

        Args:
            *_args: The check's arguments (unused).

        Returns:
            A failing verdict, too late to count.

        """
        await asyncio.sleep(1)
        return CheckVerdict(ok=False)

    rig.check.side_effect = slow

    async with asyncio.timeout(_CHECK_BOUND_S):
        response = await rig.gateway.complete(_MESSAGES)
    decision = current_route_decision()

    assert response.model == "sonnet-use1"
    assert decision is not None
    assert decision.check_verdict == "skipped"
    rig.inc.assert_any_call(verdict="skipped")


@pytest.mark.asyncio
async def test_check_never_logs_draft(
    catalog_raw: dict[str, object],
    routes_raw: dict[str, object],
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Test that a failing check logs its error code and never the draft.

    **Why this test is important:**
      - A draft is customer content; the log pipeline is not cleared to carry it.

    **What it tests:**
      - a checker raising a coded error sends the draft unchecked
      - neither the captured log records nor the captured output contain the draft

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).
        caplog: Captures stdlib log records.
        capsys: Captures what the structured logger prints.

    """
    rig = _Adaptive(catalog_raw, routes_raw, _Setup(ctx=_PLAIN, escalation=_CHECKED))
    rig.check.side_effect = AppError(ErrorCode.UNAVAILABLE, "overlord down")
    _ = capsys.readouterr()

    response = await rig.gateway.complete([LLMMessage(role="user", content=_DRAFT_TEXT)])
    out = capsys.readouterr()

    assert response.content == _DRAFT_TEXT
    assert _DRAFT_TEXT not in caplog.text
    assert _DRAFT_TEXT not in out.out + out.err


@pytest.mark.asyncio
async def test_org_policy_overrides_escalation_and_stream_policy(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that an org's routing policy overrides the deployment's escalation settings.

    **Why this test is important:**
      - An admin sets escalation and the stream policy per org in the console; if the
        gateway kept reading only its own config, the saved setting would do nothing.

    **What it tests:**
      - with the deployment's check on and streams passed through, an org policy with
        ``stream_policy: buffered`` gets its stream checked once
      - an org policy with ``escalate: false`` turns the check off for that org's calls
      - an org with no override keeps the deployment's settings (its call is checked)

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    buffered = _Adaptive(
        catalog_raw,
        routes_raw,
        _Setup(
            ctx=_PLAIN,
            escalation=_CHECKED,
            policies={"org-1": {"stream_policy": "buffered"}},
        ),
    )
    off = _Adaptive(
        catalog_raw,
        routes_raw,
        _Setup(ctx=_PLAIN, escalation=_CHECKED, policies={"org-1": {"escalate": False}}),
    )
    other = _Adaptive(
        catalog_raw,
        routes_raw,
        _Setup(ctx=_PLAIN, escalation=_CHECKED, policies={"org-2": {"escalate": False}}),
    )

    _ = "".join([t async for t in await buffered.gateway.stream(_MESSAGES)])
    _ = await off.gateway.complete(_MESSAGES)
    _ = await other.gateway.complete(_MESSAGES)

    buffered.check.assert_awaited_once()
    off.check.assert_not_awaited()
    other.check.assert_awaited_once()


@pytest.mark.asyncio
async def test_org_policy_turns_the_check_on_over_a_deployment_without_one(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that an org policy can turn the draft check on where the deployment's is off.

    **Why this test is important:**
      - The check was built only when the deployment's own ``escalation.check`` was set,
        so an org that chose ``escalate: true, check: overlord`` saved a setting that did
        nothing whenever the deployment kept the check off, though a checker was wired.

    **What it tests:**
      - with the deployment's escalation off and a checker wired, an org policy with
        ``escalate: true`` and ``check: overlord`` gets its call checked
      - an org with no override keeps the deployment's settings (its call is unchecked)

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    opted_in = _Adaptive(
        catalog_raw,
        routes_raw,
        _Setup(
            ctx=_PLAIN,
            policies={"org-1": {"escalate": True, "check": "overlord"}},
        ),
    )
    default = _Adaptive(
        catalog_raw,
        routes_raw,
        _Setup(ctx=_PLAIN, policies={"org-2": {"escalate": True, "check": "overlord"}}),
    )

    _ = await opted_in.gateway.complete(_MESSAGES)
    _ = await default.gateway.complete(_MESSAGES)

    opted_in.check.assert_awaited_once()
    default.check.assert_not_awaited()
