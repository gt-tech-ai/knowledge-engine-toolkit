"""``TokenLedger`` — the swappable contract for AI token usage, cost and budgets.

Every model call is recorded against a ``UsageScope`` (an organization, optionally
narrowed to a team, workspace and user); a caller asks ``check_budget`` before a call and
``record``s what it used after. Backends honour two semantics:

- **Fail-open.** A ledger outage never blocks a model call: ``check_budget`` answers
  ``allowed=True`` with a reason naming the outage, and ``record`` logs and counts a
  failure instead of raising.
- **At-least-once.** A recorded usage may be delivered to the durable ledger more than
  once; each ``UsageRecord`` carries the ids (``trace_id`` + ``ts``) a durable consumer
  de-duplicates on.

Every usage names its call **kind** (``operation``: ``CallKind``) and, separately, the
pipeline **step** that made it; a call the budget refused is recorded too
(``record_refusal``), as a zero-token ``refusal`` entry carrying its machine reason,
the binding limit and, when known, the enforcement that refused it.

Money is ``Decimal`` throughout, never ``float``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from techai_webutils.core.errors.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.lifecycle import ManagedResource

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime


class Period(StrEnum):
    """The window a usage summary or a budget covers."""

    DAILY = "daily"
    """The current UTC calendar day."""
    MONTHLY = "monthly"
    """The current UTC calendar month."""
    ROLLING_30D = "rolling_30d"
    """The trailing 30 days."""


class CallKind(StrEnum):
    """What kind of call a usage is: the value of ``UsageRecord.operation``.

    The pipeline step that made the call is ``UsageRecord.step``, never part of the kind.
    """

    LLM_COMPLETE = "llm_complete"
    """A unary model completion."""
    LLM_STREAM = "llm_stream"
    """A streamed model completion."""
    EMBED = "embed"
    """An embedding call (single or batch)."""
    REFUSAL = "refusal"
    """A call the budget or request quota refused: zero tokens, zero cost."""


REFUSAL_MODEL = "none"
"""The ``UsageRecord.model`` of a refusal: no model was chosen before the call refused."""


@dataclass(frozen=True, slots=True)
class UsageScope:
    """Who a usage is charged to: an organization, optionally narrowed further."""

    org_id: str
    """The organization (required; every counter and budget is keyed by it)."""
    team_id: str | None = None
    """The team within the organization, when known."""
    workspace_id: str | None = None
    """The workspace the call ran in, when known."""
    user_id: str | None = None
    """The end user, when known."""
    team_ids: tuple[str, ...] = ()
    """Every team of the caller, the charged ``team_id`` among them or not. Only the
    enforcement ceiling read widens to them; counters and limits stay on ``team_id``.
    Empty reads exactly the charged nodes. Each id can only tighten enforcement (its
    team's ceiling joins the strictest fold), so it must list every team the
    authenticated caller belongs to, derived on the server, never taken from request
    input: a team left out drops its ceiling. Every id is read under ``org_id``, so
    another organization's team is never reached."""

    def __post_init__(self) -> None:
        """Reject a scope with no organization (``INVALID_INPUT``).

        Raises:
            AppError: Usage scope requires an org_id.

        """
        if not self.org_id:
            raise AppError(ErrorCode.INVALID_INPUT, "usage scope requires an org_id")


type UsageScopeProvider = Callable[[], UsageScope | None]
"""Returns the current request's ``UsageScope``, or ``None`` outside a request (injected;
the composition root passes a reader of its request context, so the engine holds no
request global)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RouteRecord:
    """How the model gateway routed one call, as recorded on its usage."""

    decider: str = ""
    """Who decided the route: ``user``, ``admin_pin``, ``overlord`` or ``local``."""
    reason: str = ""
    """Why this route (``passthrough``, ``pinned``, ``failover``, …)."""
    confidence: float = 0.0
    """The classifier's confidence in ``task_class``."""
    escalated: bool = False
    """Whether the plan escalated to a stronger model."""
    task_class: str = ""
    """The task class the classifier chose (``lookup``, ``synthesis``, …)."""
    served_model: str = ""
    """The catalog id (``provider/model``) of the model that served; the endpoint's own
    model id is ``endpoint_model`` on the route decision."""
    policy_commit: str = ""
    """The commit of the stored routing policy the call was planned under; empty when
    the policy came from configuration."""


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageRecord:
    """One model call's token usage and cost, as recorded against a scope."""

    scope: UsageScope
    """Who the usage is charged to."""
    model: str
    """The model that served the call (the price-table key)."""
    operation: str
    """The call kind: a ``CallKind`` value (a consumer's own kinds, such as an ingestion
    stage, are plain strings)."""
    input_tokens: int
    """Prompt tokens."""
    output_tokens: int
    """Completion tokens."""
    ts: datetime
    """When the call happened (timezone-aware)."""
    embed_tokens: int = 0
    """Embedding tokens (embedding calls)."""
    cost_usd: Decimal = field(default_factory=lambda: Decimal(0))
    """The call's cost in US dollars (``cost_of`` against the price table)."""
    pricing_version: str = ""
    """Version of the price table ``cost_usd`` was computed with."""
    trace_id: str = ""
    """The call's trace id (hex), for correlation and de-duplication."""
    step: str = ""
    """The pipeline step that made the call (``generate``, ``rewrite``, ``title``, …)."""
    latency_ms: int = 0
    """Wall time of the call in milliseconds (a stream: until its terminal usage)."""
    route: RouteRecord | None = None
    """How the gateway routed the call; ``None`` when no gateway served it."""
    cache_hit: bool = False
    """Whether the semantic cache answered the call (zero tokens, zero cost)."""
    pricing_model: str = ""
    """The price-table key the cost was computed under when it differs from ``model``
    (the gateway's catalog id for the call); empty when ``model`` was the key."""
    price_basis: str = ""
    """The basis of the price that costed the call (``list``, ``contract`` or
    ``shadow``); empty when the model had no price."""
    reason: str = ""
    """A refusal's machine reason (``budget_exhausted``, ``quota_exceeded``, …)."""
    binding: str = ""
    """A refusal's binding limit, ``<level>:<id>:<period>``."""
    enforcement: Enforcement | None = None
    """A refusal's enforcement: the level that refused, floored at any ceiling."""


class Enforcement(StrEnum):
    """How an exhausted budget is enforced."""

    SHADOW = "shadow"
    """Serve and count; never reject (the default)."""
    SOFT = "soft"
    """Reject an exhausted budget; a ledger error serves (fail open)."""
    HARD = "hard"
    """Reject an exhausted budget; a ledger error rejects (fail closed)."""


LEDGER_UNAVAILABLE_REASON = "ledger_unavailable_fail_open"
"""The ``BudgetDecision.reason`` of a backend that failed open: the ledger couldn't
answer, so the budget is unknown (an enforcement policy may still fail closed on it)."""

LIMITS_STALE_REASON = "limits_stale"
"""The ``BudgetDecision.reason`` of a check whose budget is marked as capped but whose
limits hash is gone (its refresher stopped): the cap is known to exist, its size is not.
The decision's ``enforcement`` is the marked level and ``binding`` the marked limit; only
a ``hard`` one refuses the call."""


@dataclass(frozen=True, slots=True)
class BudgetDecision:
    """Whether a scope may make another model call, and how much budget is left."""

    allowed: bool
    """True when the call may proceed (always True when the ledger fails open)."""
    reason: str
    """Why: ``within_budget``, ``budget_exhausted``, ``shadow``,
    ``ledger_unavailable_fail_open``, …"""
    remaining_tokens: int | None
    """Tokens left in the window, or ``None`` when no token limit applies."""
    remaining_cost_usd: Decimal | None
    """Dollars left in the window, or ``None`` when no cost limit applies."""
    enforcement: Enforcement | None = None
    """The budget's own enforcement as its owner stored it, or ``None`` when the backend
    does not know it (a ``per_budget`` policy then uses its own)."""
    binding: str = ""
    """The limit that decided, ``<level>:<id>:<period>`` (``workspace:w1:monthly``); empty
    when the backend does not name it or nothing limited the call."""
    resets_at: datetime | None = None
    """When the refusing budget frees up (UTC): the next day or the next reset day.
    ``None`` for a decision that allows the call, and for a rolling window (spend frees
    up day by day)."""
    ceiling: Enforcement | None = None
    """The strictest enforcement ceiling on the scope's nodes, or ``None`` when none is
    set (or the backend has none). The budget policy floors whatever level it applies
    at it, its own or the budget's: a ceiling only ever tightens enforcement."""


_BINDING_PARTS = 3
"""A binding names three parts: ``<level>:<id>:<period>``."""

_LEVEL_NAMES = {"org": "organization"}
"""A binding level's name in a refusal message, where it differs from the level."""

_PERIOD_NAMES = {"rolling_30d": "rolling 30 days", "rpm": "per minute"}
"""A binding period's name in a refusal message, where it differs from the period."""


def describe_binding(binding: str, org_id: str) -> str:
    """Name the limit a refusal hit, for its error message.

    Args:
        binding: The binding limit, ``<level>:<id>:<period>`` (``workspace:w1:monthly``);
            empty when the backend did not name it.
        org_id: The caller's organization, named when ``binding`` is empty or malformed,
            and for an org-level binding (whose id the binding may leave as ``-``).

    Returns:
        The exhausted scope and its window (``workspace w1 (monthly)``), or
        ``organization <org_id>`` when no binding limit is named.

    """
    parts = binding.split(":")
    if len(parts) != _BINDING_PARTS or not all(parts):
        return f"organization {org_id}"
    level, scope_id, period = parts
    if level == "org":
        scope_id = org_id
    name = _LEVEL_NAMES.get(level, level)
    return f"{name} {scope_id} ({_PERIOD_NAMES.get(period, period)})"


def format_resets_at(value: datetime | None) -> str:
    """Return when a refusing limit frees up, as a refusal's ``resets_at`` detail.

    Args:
        value: The instant the limit's window resets; ``None`` when it has none.

    Returns:
        An RFC 3339 UTC timestamp ending in ``Z``, or an empty string for ``None``.

    """
    if value is None:
        return ""
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class UsageSummary:
    """Aggregated usage of a scope over a period."""

    scope: UsageScope
    """The scope summarized."""
    period: Period
    """The window summarized."""
    input_tokens: int = 0
    """Total prompt tokens."""
    output_tokens: int = 0
    """Total completion tokens."""
    embed_tokens: int = 0
    """Total embedding tokens."""
    cost_usd: Decimal = field(default_factory=lambda: Decimal(0))
    """Total cost in US dollars over every price basis, for reconciliation; a budget
    meters ``metered_cost_usd``, never this sum."""
    cost_by_basis: Mapping[str, Decimal] = field(default_factory=dict[str, Decimal])
    """Cost in US dollars per price basis (``list``, ``contract``, ``shadow``); empty
    when the backend does not split it."""
    metered_bases: tuple[str, ...] = ()
    """The bases a budget meters over this window (the headline basis): ``list`` and
    ``contract`` when any of that spend is above zero, else ``shadow``; empty when the
    backend does not split cost by basis."""

    @property
    def metered_cost_usd(self) -> Decimal:
        """The cost a budget meters: the sum over ``metered_bases``.

        Returns:
            The metered cost in US dollars; ``cost_usd`` when the backend does not split
            cost by basis.

        """
        if not self.metered_bases:
            return self.cost_usd
        return sum(
            (self.cost_by_basis.get(basis, Decimal(0)) for basis in self.metered_bases),
            Decimal(0),
        )


class TokenLedger(ManagedResource, ABC):
    """Records AI token usage and answers budget questions (fail-open, at-least-once).

    Composes ``ManagedResource`` (ARCHITECTURE.md#interface-composition): the Redis
    backend owns a client and a remote backend a channel, so a ledger is an async context
    manager.
    """

    @abstractmethod
    async def check_budget(self, scope: UsageScope) -> BudgetDecision:
        """Return whether ``scope`` may make another call.

        It never raises for a ledger outage.

        Args:
            scope: The org, workspace and user making the call.

        Returns:
            Whether the call may proceed, and why not when it may not.

        """

    @abstractmethod
    async def admit(self, scope: UsageScope) -> BudgetDecision:
        """Count one request against ``scope``'s per-minute request quotas.

        A server calls it once per query, before any model call, so a query's rewrite,
        generation and title count once. It never raises for a ledger outage; a backend
        with no quotas allows.

        Args:
            scope: The org, team, workspace and user making the query.

        Returns:
            Whether the query may proceed; when it may not, ``reason`` is
            ``quota_exceeded`` and ``binding`` names the quota (``<level>:<id>:rpm``).

        """

    @abstractmethod
    async def record(self, usage: UsageRecord) -> None:
        """Record one call's usage; best-effort, never raises for a ledger outage.

        Args:
            usage: One call's tokens and cost.

        """

    @abstractmethod
    async def record_refusal(
        self,
        scope: UsageScope,
        step: str,
        reason: str,
        binding: str,
        enforcement: Enforcement | None = None,
    ) -> None:
        """Record a call the budget refused, as a zero-token ``refusal`` entry.

        Best-effort, never raises for a ledger outage; it counts no tokens.

        Args:
            scope: Who the refused call was charged to.
            step: The pipeline step that was refused.
            reason: The machine reason (``budget_exhausted``, ``quota_exceeded``, …).
            binding: The limit that refused, ``<level>:<id>:<period>``; empty when
                unknown.
            enforcement: The level that refused (``soft`` or ``hard``); ``None`` when
                the decision carried none.

        """

    @abstractmethod
    async def usage(self, scope: UsageScope, period: Period) -> UsageSummary:
        """Return ``scope``'s aggregated usage over ``period``.

        Args:
            scope: The org, workspace and user to total.
            period: The window to total over.

        Returns:
            The scope's tokens and cost in ``period``.

        """
