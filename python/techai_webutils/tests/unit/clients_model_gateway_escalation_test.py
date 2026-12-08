"""Unit tests for plan consumption (``directives.py``) and escalation (``escalation.py``).

Both modules are pure functions over catalog refs and plans, so they run without a
gateway; the gateway's wiring of them is ``clients_model_gateway_routed_test.py``.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from techai_webutils.clients.model_gateway.routed.directives import (
    TRIMMED_HISTORY,
    endpoint_config,
    trim_history,
    within_plan_caps,
)
from techai_webutils.clients.model_gateway.routed.escalation import (
    pre_escalate,
    rerun_chain,
)
from techai_webutils.clients.model_gateway.routed.settings import EscalationSettings
from techai_webutils.core.interfaces.llm import LLMConfig, LLMMessage
from techai_webutils.core.types.routing import (
    Capabilities,
    CatalogEndpointRef,
    ContextStrategy,
    Plan,
    ReasoningLevel,
)

_ON = EscalationSettings(enabled=True)
"""Escalation on with the default threshold (0.72) and one step."""


def _ref(
    name: str, quality: float, *, ttft_ms: int = 500, reasoning: bool = False
) -> CatalogEndpointRef:
    """Return a catalog ref with the given priors.

    Args:
        name: The model name (``test/<name>``).
        quality: The quality prior.
        ttft_ms: The latency prior.
        reasoning: Whether the model takes a reasoning level.

    Returns:
        The ref.

    """
    return CatalogEndpointRef(
        model_id=f"test/{name}",
        endpoint="use1",
        capabilities=Capabilities(
            context_tokens=100_000, max_output=4096, reasoning=reasoning
        ),
        quality=quality,
        ttft_ms=ttft_ms,
        region="us-east-1",
        zero_retention=True,
    )


_SMALL, _MID, _BIG = _ref("small", 0.6), _ref("mid", 0.75), _ref("big", 0.9)
"""Three endpoints in ascending quality."""


def _plan(
    ordered: tuple[CatalogEndpointRef, ...],
    *,
    confidence: float = 0.9,
    escalate: bool = False,
) -> Plan:
    """Return a plan over ``ordered``.

    Args:
        ordered: The planned endpoints.
        confidence: The plan's confidence.
        escalate: Whether the planner asked to escalate.

    Returns:
        The plan.

    """
    return Plan(
        route="synthesis", confidence=confidence, ordered=ordered, escalate=escalate
    )


def test_executor_applies_reasoning_level_when_endpoint_supports_it() -> None:
    """Test that the plan's reasoning level reaches an endpoint that takes one.

    **Why this test is important:**
      - The planner decides how hard a reasoning model should think; dropping the level
        would serve every hard task at the provider's default.

    **What it tests:**
      - a reasoning endpoint gets ``reasoning_level=high`` on a copy of the call's config
      - the caller's other settings are kept and its config object is not mutated

    """
    config = LLMConfig(max_tokens=512)

    applied = endpoint_config(config, _ref("r", 0.9, reasoning=True), ReasoningLevel.HIGH)

    assert applied is not None
    assert (applied.reasoning_level, applied.max_tokens) == ("high", 512)
    assert not config.reasoning_level


def test_executor_ignores_reasoning_level_when_endpoint_does_not_support_it() -> None:
    """Test that a model without a reasoning knob gets the call's config unchanged.

    **Why this test is important:**
      - A provider handed a reasoning level it cannot take may reject the call.

    **What it tests:**
      - a non-reasoning endpoint gets the caller's config object as is, ``None`` included

    """
    config = LLMConfig(max_tokens=512)

    assert endpoint_config(config, _SMALL, ReasoningLevel.HIGH) is config
    assert endpoint_config(None, _SMALL, ReasoningLevel.HIGH) is None


def test_context_strategy_trims_history_and_context() -> None:
    """Test that the context strategy decides how much history is sent.

    **Why this test is important:**
      - A simple follow-up does not need a long transcript; sending it costs tokens and
        latency on every turn.

    **What it tests:**
      - ``full`` sends every message
      - ``trimmed`` keeps the system messages and the last ``TRIMMED_HISTORY`` others
      - ``minimal`` keeps the system messages and the last user message only

    """
    system = LLMMessage(role="system", content="answer from the passages")
    turns = [
        LLMMessage(role="user" if i % 2 == 0 else "assistant", content=f"turn {i}")
        for i in range(TRIMMED_HISTORY + 4)
    ]
    messages = [system, *turns]

    assert trim_history(messages, ContextStrategy.FULL) == messages
    assert trim_history(messages, ContextStrategy.TRIMMED) == [
        system,
        *turns[-TRIMMED_HISTORY:],
    ]
    last_user = next(m for m in reversed(turns) if m.role == "user")
    assert trim_history(messages, ContextStrategy.MINIMAL) == [system, last_user]


def test_plan_caps_only_tighten_policy_caps() -> None:
    """Test that a plan's caps drop endpoints over them and never add one back.

    **Why this test is important:**
      - The planner may lower the ceiling for a cheap task; it must never raise the
        tenant's, and the policy filter already dropped what is over the policy cap.

    **What it tests:**
      - an endpoint over the plan's cost or latency cap is dropped as ``over_cap``
      - without plan caps every planned endpoint is kept
      - the kept endpoints are a subset of the planned ones, in order

    """
    cheap, slow = _ref("cheap", 0.6, ttft_ms=300), _ref("slow", 0.8, ttft_ms=3000)
    costs = {cheap.key: Decimal("0.001"), slow.key: Decimal("0.01"), _BIG.key: None}
    plan = Plan(
        route="lookup",
        confidence=0.9,
        ordered=(slow, cheap, _BIG),
        max_cost_usd=Decimal("0.005"),
        max_latency_ms=1000,
    )

    kept, rejected = within_plan_caps(plan, costs.get)
    unbounded, none_rejected = within_plan_caps(_plan((slow, cheap)), costs.get)

    assert kept == (cheap, _BIG)
    assert rejected == {slow.key: "over_cap"}
    assert unbounded == (slow, cheap)
    assert none_rejected == {}


def test_low_confidence_starts_at_next_stronger_candidate() -> None:
    """Test that an unsure plan starts one step up the quality ladder.

    **Why this test is important:**
      - A low-confidence class is the case a cheap model most often gets wrong; one
        step up is the cheapest fix.

    **What it tests:**
      - below the threshold the next-stronger endpoint (not the strongest) goes first,
        the original first follows, and the reason is ``low_confidence``
      - at or above the threshold, or with escalation off, the order is unchanged
      - a planner's explicit ``escalate`` escalates whatever its confidence

    """
    ordered = (_SMALL, _BIG, _MID)

    unsure = pre_escalate(_plan(ordered, confidence=0.5), _ON, blocked=())
    sure = pre_escalate(_plan(ordered, confidence=0.9), _ON, blocked=())
    off = pre_escalate(_plan(ordered, confidence=0.5), EscalationSettings(), blocked=())
    asked = pre_escalate(_plan(ordered, escalate=True), _ON, blocked=())

    assert unsure.ordered == (_MID, _SMALL, _BIG)
    assert (unsure.escalated, unsure.reason) == (True, "low_confidence")
    assert sure.ordered == ordered
    assert not sure.escalated
    assert off.ordered == ordered
    assert (asked.escalated, asked.reason) == (True, "planner")


def test_escalation_bounded_by_max_escalations() -> None:
    """Test that escalation never takes more steps than configured.

    **Why this test is important:**
      - Every step up costs more; the bound is the operator's ceiling on that spend.

    **What it tests:**
      - with ``max_escalations=0`` nothing escalates
      - after one pre-escalation step a rejected draft gets no rerun under a bound of 1
      - under a bound of 2 the rerun starts at the next-stronger endpoint after the one
        that served

    """
    ordered = (_SMALL, _MID, _BIG)
    zero = EscalationSettings(enabled=True, max_escalations=0)

    none = pre_escalate(_plan(ordered, confidence=0.1), zero, blocked=())

    assert not none.escalated
    assert rerun_chain(ordered, _MID, _ON, steps_taken=1) == ()
    two = EscalationSettings(enabled=True, max_escalations=2)
    assert rerun_chain((_SMALL, _BIG, _MID), _SMALL, two, steps_taken=1) == (_MID, _BIG)


def test_escalation_blocked_by_hard_cap() -> None:
    """Test that a stronger model the caps removed is reported, never served.

    **Why this test is important:**
      - Escalation must not break a tenant's cost or latency cap; when the cap is why
        it could not escalate, the decision has to say so.

    **What it tests:**
      - with no stronger endpoint left but one dropped by a cap, the order is unchanged
        and the reason is ``escalation_blocked_by_cap``
      - with no stronger endpoint anywhere the reason stays empty

    """
    blocked = pre_escalate(_plan((_MID,), confidence=0.1), _ON, blocked=(_BIG,))
    top = pre_escalate(_plan((_BIG,), confidence=0.1), _ON, blocked=(_SMALL,))

    assert blocked.ordered == (_MID,)
    assert (blocked.escalated, blocked.reason) == (False, "escalation_blocked_by_cap")
    assert (top.escalated, top.reason) == (False, "")


@given(
    qualities=st.lists(st.floats(min_value=0.0, max_value=1.0), min_size=1, max_size=6),
    confidence=st.floats(min_value=0.0, max_value=1.0),
    escalate=st.booleans(),
    max_escalations=st.integers(min_value=0, max_value=3),
)
def test_escalation_never_exceeds_caps_for_any_plan(
    qualities: list[float], confidence: float, *, escalate: bool, max_escalations: int
) -> None:
    """Test that escalation only reorders the planned (already capped) endpoints.

    **Why this test is important:**
      - The planned endpoints are exactly those within the policy and plan caps; an
        escalation that introduced any other endpoint could exceed a cap.

    **What it tests:**
      - for any qualities, confidence and bound, the escalated order is a permutation
        of the planned order
      - its first endpoint is never weaker than the planned first

    Args:
        qualities: The planned endpoints' quality priors, in plan order.
        confidence: The plan's confidence.
        escalate: Whether the planner asked to escalate.
        max_escalations: The escalation bound.

    """
    ordered = tuple(_ref(f"m{i}", q) for i, q in enumerate(qualities))
    settings = EscalationSettings(enabled=True, max_escalations=max_escalations)

    result = pre_escalate(
        _plan(ordered, confidence=confidence, escalate=escalate), settings, blocked=()
    )

    assert sorted(r.key for r in result.ordered) == sorted(r.key for r in ordered)
    assert result.ordered[0].quality >= ordered[0].quality


@pytest.mark.parametrize("threshold", [0.5, 0.72])
def test_confidence_at_the_threshold_does_not_escalate(threshold: float) -> None:
    """Test that only a confidence strictly below the threshold escalates.

    **Why this test is important:**
      - The threshold is a tuning knob; an off-by-one at it would escalate every call
        the classifier scored exactly at the line.

    **What it tests:**
      - a plan whose confidence equals the threshold keeps its order

    Args:
        threshold: The configured threshold.

    """
    settings = EscalationSettings(enabled=True, confidence_threshold=threshold)

    result = pre_escalate(
        _plan((_SMALL, _BIG), confidence=threshold), settings, blocked=()
    )

    assert not result.escalated
