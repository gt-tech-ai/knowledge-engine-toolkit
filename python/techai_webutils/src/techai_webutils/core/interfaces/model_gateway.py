"""``ModelGateway``: per-request model selection, failover and routing.

The routing is cost-aware.

A gateway **is** an ``LLMProvider`` (it composes the core contract), so it drops in
wherever a provider is injected; its one extra method, ``await resolve(ctx)``, names the
provider that would serve a ``RouteContext``. Request context reaches a gateway through an
injected ``RouteContextProvider``; the toolkit owns no request-scope global.

Every call a gateway serves leaves a ``RouteDecision`` in a request-scoped slot
(``current_route_decision()``), so decorators outside the gateway (audit, tracing,
accounting) can read which model served it — streams included, since a stream yields only
text. The slot is an output: only gateway backends set it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from techai_webutils.core.interfaces.llm import LLMProvider

if TYPE_CHECKING:
    from decimal import Decimal


@dataclass(frozen=True, slots=True)
class RouteContext:
    """Who is asking and for what: the inputs to a routing decision."""

    tenant_id: str = ""
    """The organization the request belongs to (keys tenant routing policy)."""
    workspace_id: str = ""
    """The workspace within the tenant (a workspace policy overrides the tenant's)."""
    step: str = ""
    """The pipeline step (``rewrite``, ``generate``, …): each has its own default
    route."""
    slo: str = ""
    """The objective the ranker optimises (``quality``, ``cost``, ``latency``,
    ``balanced``); empty defers to the tenant policy's objective, then the gateway's
    default."""
    model_preference: str | None = None
    """The end user's explicit model choice (a catalog id), honoured only within
    policy."""
    team_id: str = ""
    """The team the call is charged to (empty when the caller has none); attribution
    only."""
    user_id: str = ""
    """The end user making the call (empty for a system call); attribution only."""
    conversation_id: str = ""
    """The conversation the call belongs to; empty makes the call ineligible for a
    sticky plan."""
    request_id: str = ""
    """The request the call serves (empty when the caller has none); joins a training
    label to the decision logged for the same request."""
    training_contribute: bool = False
    """Whether the tenant's policy lets this request become a training sample; a sample
    sink drops a teacher label without it."""


@dataclass(frozen=True, slots=True)
class RouteAttempt:
    """One endpoint the executor tried (or skipped) for a call."""

    endpoint: str
    """The endpoint's name."""
    outcome: str
    """``ok``, ``failed`` or ``breaker_open``."""
    error_code: str = ""
    """The ``ErrorCode`` of a failed attempt."""


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """How one call was routed.

    Every field is defaulted, so later stages fill it and never reshape it.
    """

    route: str = ""
    """The task class the classifier chose (``lookup``, ``synthesis``, …)."""
    confidence: float = 0.0
    """The classifier's confidence in ``route``."""
    model_id: str = ""
    """The catalog id (``provider/model``) of the model that served."""
    endpoint: str = ""
    """The endpoint that served."""
    endpoint_model: str = ""
    """The provider's own model id the endpoint ran (its ``llm.model``); the catalog id
    is ``model_id``."""
    price_basis: str = ""
    """The basis (``list``, ``contract`` or ``shadow``) of the price that costed the call;
    empty when the model is unpriced or nothing was served."""
    candidates: tuple[str, ...] = ()
    """The ranked endpoints the plan offered, best first."""
    rejections: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    """Endpoint → why the filter or ranker dropped it (``capability``, ``data_policy``,
    …)."""
    attempts: tuple[RouteAttempt, ...] = ()
    """What the executor tried, in order."""
    reason: str = ""
    """Why this route (``passthrough``, ``pinned``, ``failover``, ``classifier_degraded``,
    …)."""
    shadow: bool = False
    """Whether this is a shadow decision (computed, never served)."""
    mode: str = "user"
    """The tenant's routing mode: ``user`` or ``overlord``."""
    decider: str = "local"
    """Who decided: ``user``, ``admin_pin``, ``overlord`` or ``local``."""
    escalated: bool = False
    """Whether the plan escalated to a stronger model."""
    estimated_cost: Decimal | None = None
    """The plan's estimated cost of the call, in US dollars."""
    actual_cost: Decimal | None = None
    """The call's cost from the provider's usage, in US dollars (``None`` when the model
    is unpriced or nothing was served)."""
    tokens: int = 0
    """Input plus output tokens the call used."""
    tokens_in: int = 0
    """Input tokens the call used."""
    tokens_out: int = 0
    """Output tokens the call used."""
    ttft_ms: int | None = None
    """Milliseconds from planning to a stream's first item; ``None`` for a completion."""
    latency_ms: int = 0
    """Milliseconds from planning to the end of the call (a stream's last item)."""
    outcome: str = ""
    """How the call ended: ``ok``, ``failed`` (every endpoint failed, or a permanent
    error), ``escalated`` (served after a step up) or ``cancelled`` (a stream the
    caller closed early); empty before it runs."""
    selection_propensity: float = 1.0
    """The probability the ranker put the served-first candidate first (1.0 for a
    deterministic ranker or a decider that is not a ranker); off-policy evaluation
    weighs each decision by it."""
    served_rank: int = 0
    """The served endpoint's position in ``candidates`` (0 is the first choice)."""
    ranker_version: str = ""
    """The ranker (and its prior snapshot) that ordered the candidates."""
    classifier_version: str = ""
    """The classifier (and its artifact version) that chose the route."""
    shadow_task_class: str = ""
    """The shadow classifier's class for the same request (empty without one)."""
    shadow_classifier_version: str = ""
    """The shadow artifact's version."""
    agreed: bool | None = None
    """On a shadow decision: whether it chose the live decision's first model;
    ``None`` when nothing was compared."""
    cost_delta: Decimal | None = None
    """On a shadow decision: its first model's estimated cost minus the live one's,
    in US dollars; ``None`` when either is unpriced."""
    escalation_reason: str = ""
    """Why the call escalated (``low_confidence``, ``planner``, ``check_rejected``) or
    why it could not (``escalation_blocked_by_cap``); empty when it did not try."""
    check_verdict: str = ""
    """The post-check's verdict: ``ok``, ``rejected``, or ``skipped`` (it timed out or
    failed, so the draft was sent unchecked); empty when no check ran."""
    sticky: bool = False
    """Whether the plan came from the conversation's sticky-plan cache."""
    policy_commit: str = ""
    """The commit of the stored routing policy the call was planned under; empty when
    the policy came from configuration (or the store names no commits)."""


RouteContextProvider = Callable[[], RouteContext]
"""Returns the current request's ``RouteContext`` (injected; may read request context)."""


_DECISION: ContextVar[RouteDecision | None] = ContextVar("route_decision", default=None)
"""The current request's last route decision (set by gateway backends only)."""


def current_route_decision() -> RouteDecision | None:
    """Return the route decision of the last call served in this context.

    ``None`` when there is none.

    Returns:
        The route decision of the last call a gateway served in this context.

    """
    return _DECISION.get()


def set_route_decision(decision: RouteDecision) -> None:
    """Record ``decision`` as this context's route decision (gateway backends only).

    Args:
        decision: How the gateway routed the current call.

    """
    _ = _DECISION.set(decision)


class ModelGateway(LLMProvider, ABC):
    """An ``LLMProvider`` that chooses, per request, which provider serves."""

    @abstractmethod
    async def resolve(self, ctx: RouteContext) -> LLMProvider:
        """Return the provider that would serve ``ctx`` (the first endpoint of its plan).

        Async because planning may consult a classifier, a ledger or a remote planner.

        Args:
            ctx: The request's routing context (step, tenant, SLO).

        Returns:
            The provider for the first endpoint of the plan ``ctx`` gets.

        """
