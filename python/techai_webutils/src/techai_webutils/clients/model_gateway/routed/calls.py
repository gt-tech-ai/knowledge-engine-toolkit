"""The routed gateway's per-call helpers: what a call needs and what its decision says.

Pure functions over a call's messages, config and plan, shared by ``RoutedGateway``:
the size estimate (characters / 4), the query a classifier reads, the decision a plan
describes, and the stream wrappers that finalize a decision once the stream is consumed.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING

from techai_webutils.core.interfaces.model_gateway import RouteDecision
from techai_webutils.core.types.routing import RouteRequirements

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Mapping

    from techai_webutils.core.interfaces.llm import LLMConfig, LLMMessage, StreamUsage
    from techai_webutils.core.types.routing import Plan

_CHARS_PER_TOKEN = 4
"""The prompt-size estimate's characters per token (a documented approximation)."""


def requirements_of(
    messages: list[LLMMessage], config: LLMConfig | None, *, streaming: bool
) -> RouteRequirements:
    """Estimate what a call needs from its messages and per-call config.

    Args:
        messages: The conversation.
        config: Per-call settings; ``None`` uses the defaults.
        streaming: Whether the call streams.

    Returns:
        The requirements of the call.

    """
    chars = sum(len(message.content) for message in messages)
    return RouteRequirements(
        prompt_tokens=chars // _CHARS_PER_TOKEN,
        max_tokens=config.max_tokens if config is not None else 0,
        streaming=streaming,
    )


def query_of(messages: list[LLMMessage]) -> str:
    """Return the last user message (what a classifier reads).

    Args:
        messages: The conversation.

    Returns:
        The last user message (what a classifier reads).

    """
    return next((m.content for m in reversed(messages) if m.role == "user"), "")


def plan_decision(
    plan: Plan, rejections: Mapping[str, str], mode: str
) -> RouteDecision | None:
    """Return the (unserved) decision ``plan`` describes; ``None`` for an empty plan.

    Args:
        plan: The planner's plan.
        rejections: Why each filtered-out endpoint was dropped.
        mode: The routing mode recorded on the decision.

    Returns:
        The (unserved) decision ``plan`` describes; ``None`` for an empty plan.

    """
    if not plan.ordered:
        return None
    first, shadow = plan.ordered[0], plan.shadow_classification
    return RouteDecision(
        route=plan.route,
        confidence=plan.confidence,
        model_id=first.model_id,
        endpoint=first.endpoint,
        candidates=tuple(ref.key for ref in plan.ordered),
        rejections={**rejections, **plan.rejections},
        reason=plan.reason,
        mode=mode,
        decider=plan.decider,
        selection_propensity=plan.selection_propensity,
        ranker_version=plan.ranker_version,
        classifier_version=plan.classifier_version,
        shadow_task_class=shadow.route if shadow is not None else "",
        shadow_classifier_version=shadow.artifact_version if shadow is not None else "",
    )


def shadow_decision(plan: Plan, rejections: Mapping[str, str]) -> RouteDecision | None:
    """Return ``plan``'s decision flagged ``shadow``.

    It is never served; ``None`` for an empty plan.

    Args:
        plan: The shadow planner's plan.
        rejections: Why each filtered-out endpoint was dropped.

    Returns:
        ``plan``'s decision flagged ``shadow``.

    """
    decision = plan_decision(plan, rejections, mode="user")
    return None if decision is None else replace(decision, shadow=True)


async def recorded(
    items: AsyncIterator[str | StreamUsage],
    finish: Callable[[tuple[int, int], str], None],
    *,
    text_only: bool,
) -> AsyncIterator[str | StreamUsage]:
    """Re-yield ``items`` and call ``finish(usage, outcome)`` once the stream ends.

    Only text is re-yielded when ``text_only``. The outcome is ``ok`` for a stream read
    to its end, ``failed`` for one whose provider raised, and ``cancelled`` for one the
    caller closed (or whose task was cancelled) first.
    Whatever the provider's stream raises is recorded, then re-raised unchanged.

    Args:
        items: The served stream.
        finish: Called with the input and output token counts and the outcome.
        text_only: Whether to drop the ``StreamUsage`` item.

    Yields:
        Each item, text only when ``text_only``.

    """
    usage: list[tuple[int, int]] = []
    outcome = "cancelled"
    try:
        async for item in _noting_usage(items, usage, text_only=text_only):
            yield item
        outcome = "ok"
    except Exception:
        outcome = "failed"
        raise
    finally:
        finish(usage[-1] if usage else (0, 0), outcome)


async def _noting_usage(
    items: AsyncIterator[str | StreamUsage],
    usage: list[tuple[int, int]],
    *,
    text_only: bool,
) -> AsyncIterator[str | StreamUsage]:
    """Re-yield ``items``, appending each usage item's token counts to ``usage``.

    Args:
        items: The served stream.
        usage: Receives ``(input, output)`` for each usage item.
        text_only: Whether to drop the ``StreamUsage`` item.

    Yields:
        Each item, text only when ``text_only``.

    """
    async for item in items:
        if not isinstance(item, str):
            usage.append((int(item.input_tokens), int(item.output_tokens)))
            if text_only:
                continue
        yield item


async def replay(
    items: list[str | StreamUsage],
) -> AsyncIterator[str | StreamUsage]:
    """Re-yield a stream that was buffered for a post-check.

    Each item first yields to the event loop, as the provider's own stream did, so a
    consumer reading it never starves other tasks.

    Args:
        items: The buffered items, in order.

    Yields:
        Each item.

    """
    for item in items:
        await asyncio.sleep(0)
        yield item
