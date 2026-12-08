"""When a routed call moves to a stronger model (``routed.escalation``).

"Stronger" is the catalog's quality prior: the **next-stronger** endpoint of a set is the
weakest one whose quality is above the current endpoint's (ties keep the planner's
order), so each step costs as little as it can. Escalation only reorders the planned
endpoints, which already passed the policy's and the plan's caps, so a step can never
exceed a cap.

- **Pre-escalation** (``pre_escalate``): with ``enabled`` and a bound of at least one,
  a plan the planner flagged (``escalate``, reason ``planner``) or one below
  ``confidence_threshold`` (``low_confidence``) starts at the next-stronger planned
  endpoint, its original first right after it. With no stronger planned endpoint but a
  stronger one a cap removed, the order stays and the reason is
  ``escalation_blocked_by_cap``.
- **Rerun** (``rerun_chain``): after a check rejects a draft, the endpoints after the one
  that served, the next-stronger first, while steps remain under ``max_escalations``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from techai_webutils.clients.model_gateway.routed.settings import EscalationSettings
    from techai_webutils.core.types.routing import CatalogEndpointRef, Plan

BLOCKED_BY_CAP = "escalation_blocked_by_cap"
"""The reason recorded when only a capped endpoint was stronger."""


@dataclass(frozen=True, slots=True)
class Escalation:
    """The endpoints a call tries after pre-escalation, and why."""

    ordered: tuple[CatalogEndpointRef, ...]
    """The endpoints to try, the escalated one first when ``escalated``."""
    escalated: bool = False
    """Whether the order moved to a stronger endpoint."""
    reason: str = ""
    """``planner``, ``low_confidence``, ``escalation_blocked_by_cap``, or empty."""


def next_stronger(
    refs: Sequence[CatalogEndpointRef], current: CatalogEndpointRef
) -> CatalogEndpointRef | None:
    """Return the weakest of ``refs`` stronger than ``current``.

    Args:
        refs: The endpoints to choose from, in planner order.
        current: The endpoint to step up from.

    Returns:
        The weakest endpoint whose quality is above ``current``'s (the first such in
        ``refs`` on a tie), or ``None``.

    """
    stronger = [r for r in refs if r.quality > current.quality]
    return min(stronger, key=lambda r: r.quality) if stronger else None


def pre_escalate(
    plan: Plan, settings: EscalationSettings, *, blocked: Sequence[CatalogEndpointRef]
) -> Escalation:
    """Return the order a plan's call starts with.

    Args:
        plan: The plan (its endpoints within every cap).
        settings: The escalation settings.
        blocked: Endpoints a cost or latency cap removed (reported, never served).

    Returns:
        The planned order, moved one step up when the plan asks for it or is unsure.

    """
    ordered = plan.ordered
    if not settings.enabled or settings.max_escalations < 1 or not ordered:
        return Escalation(ordered)
    if plan.escalate:
        reason = "planner"
    elif plan.confidence < settings.confidence_threshold:
        reason = "low_confidence"
    else:
        return Escalation(ordered)
    up = next_stronger(ordered, ordered[0])
    if up is None:
        capped = next_stronger(blocked, ordered[0]) is not None
        return Escalation(ordered, reason=BLOCKED_BY_CAP if capped else "")
    return Escalation(
        (up, *(r for r in ordered if r != up)), escalated=True, reason=reason
    )


def rerun_chain(
    ordered: Sequence[CatalogEndpointRef],
    served: CatalogEndpointRef,
    settings: EscalationSettings,
    *,
    steps_taken: int,
) -> tuple[CatalogEndpointRef, ...]:
    """Return the endpoints a rejected draft is re-run on; empty when none may be.

    Args:
        ordered: The endpoints the call tried, in order.
        served: The endpoint whose draft was rejected.
        settings: The escalation settings.
        steps_taken: Escalation steps the call already took.

    Returns:
        The endpoints after ``served``, the next-stronger first; empty once the bound is
        reached.

    """
    if steps_taken >= settings.max_escalations or served not in ordered:
        return ()
    rest = tuple(ordered[ordered.index(served) + 1 :])
    up = next_stronger(rest, served)
    return rest if up is None else (up, *(r for r in rest if r != up))
