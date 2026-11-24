"""How the routed gateway applies a plan's directives to one call.

A plan says more than which endpoints to try (``core.types.routing.Plan``):

- ``context_strategy`` decides how much history is sent (``trim_history``): ``full``
  sends every message; ``trimmed`` the system messages and the last
  ``TRIMMED_HISTORY`` others; ``minimal`` the system messages and the last user message.
- ``reasoning_level`` reaches only an endpoint whose catalog capabilities declare
  ``reasoning`` (``endpoint_config``); any other endpoint gets the call's config as is.
- ``max_cost_usd`` and ``max_latency_ms`` drop a planned endpoint over either as
  ``over_cap`` (``within_plan_caps``). The planned endpoints already passed the policy's
  caps, so a plan cap can only tighten them.

A plan's ``tools`` are not applied: the LLM tier has no tool calling yet, so there is no
step tool list to intersect them with.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from techai_webutils.core.interfaces.llm import LLMConfig
from techai_webutils.core.types.routing import ContextStrategy

if TYPE_CHECKING:
    from collections.abc import Callable
    from decimal import Decimal

    from techai_webutils.core.interfaces.llm import LLMMessage
    from techai_webutils.core.types.routing import (
        CatalogEndpointRef,
        Plan,
        ReasoningLevel,
    )

TRIMMED_HISTORY = 6
"""The non-system messages a ``trimmed`` context keeps (the last three exchanges)."""

OVER_CAP = "over_cap"
"""The rejection reason of an endpoint over a cost or latency cap."""


def trim_history(
    messages: list[LLMMessage], strategy: ContextStrategy
) -> list[LLMMessage]:
    """Return the messages ``strategy`` sends.

    Args:
        messages: The conversation, oldest first.
        strategy: The plan's context strategy.

    Returns:
        Every message (``full``); the system messages and the last ``TRIMMED_HISTORY``
        others (``trimmed``); the system messages and the last user message
        (``minimal``). The order is kept.

    """
    if strategy == ContextStrategy.FULL:
        return messages
    system = [m for m in messages if m.role == "system"]
    rest = [m for m in messages if m.role != "system"]
    if strategy == ContextStrategy.TRIMMED:
        return [*system, *rest[-TRIMMED_HISTORY:]]
    last_user = next((m for m in reversed(rest) if m.role == "user"), None)
    return [*system, *([] if last_user is None else [last_user])]


def endpoint_config(
    config: LLMConfig | None, ref: CatalogEndpointRef, level: ReasoningLevel
) -> LLMConfig | None:
    """Return the config one endpoint is called with.

    Args:
        config: The call's config (``None``: the provider's defaults).
        ref: The endpoint about to be called.
        level: The plan's reasoning level.

    Returns:
        A copy of ``config`` with ``reasoning_level`` set when ``ref`` takes one;
        ``config`` itself otherwise.

    """
    if not ref.capabilities.reasoning:
        return config
    return replace(config or LLMConfig(), reasoning_level=str(level))


def within_plan_caps(
    plan: Plan, cost_of: Callable[[str], Decimal | None]
) -> tuple[tuple[CatalogEndpointRef, ...], dict[str, str]]:
    """Return the planned endpoints within the plan's own caps, and the ones dropped.

    Args:
        plan: The plan.
        cost_of: An endpoint key's estimated call cost (``None``: unpriced, never over
            a cost cap).

    Returns:
        The kept endpoints in plan order, and each dropped key → ``over_cap``.

    """
    kept: list[CatalogEndpointRef] = []
    rejected: dict[str, str] = {}
    for ref in plan.ordered:
        cost = cost_of(ref.key)
        over_cost = (
            plan.max_cost_usd is not None
            and cost is not None
            and cost > plan.max_cost_usd
        )
        over_latency = (
            plan.max_latency_ms is not None and ref.ttft_ms > plan.max_latency_ms
        )
        if over_cost or over_latency:
            rejected[ref.key] = OVER_CAP
        else:
            kept.append(ref)
    return tuple(kept), rejected
