"""Routing value types: what a routed model gateway filters, plans and decides over.

These are plain data shared by the routing stages (filter, classifier, ranker, planner)
and the policy store. The provider configuration each endpoint is built from stays in the
client tier's catalog; a stage sees only a ``CatalogEndpointRef`` — the endpoint's
identity, capabilities, priors and data-policy facts.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.types.route_classifier import (
    NEEDS,
    ComplexityLevel,
    QueryEmbedding,
    ShadowClassification,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What a model can do (the filter's capability check)."""

    context_tokens: int
    """Prompt plus output tokens the model accepts."""
    max_output: int
    """Most tokens the model generates in one call."""
    streaming: bool = True
    """Whether the model streams."""
    tools: bool = False
    """Whether the model accepts tool definitions."""
    json: bool = False
    """Whether the model has a JSON output mode."""
    reasoning: bool = False
    """Whether the model takes a reasoning level (``LLMConfig.reasoning_level``); a plan's
    level is ignored on a model without it."""
    vision: bool = False
    """Whether the model accepts image input."""


@dataclass(frozen=True, slots=True)
class CatalogEndpointRef:
    """One servable endpoint of a catalog model, as the routing stages see it."""

    model_id: str
    """The catalog id (``provider/model``)."""
    endpoint: str
    """The endpoint's name, unique within its model."""
    capabilities: Capabilities
    """The model's capabilities."""
    quality: float
    """The model's quality prior in ``[0, 1]``."""
    ttft_ms: int
    """The model's time-to-first-token prior, in milliseconds."""
    region: str
    """Where the endpoint runs (data residency)."""
    zero_retention: bool
    """Whether the endpoint retains no prompt or completion data."""
    leaves_cloud_boundary: bool = False
    """Whether calls leave the deployment's own cloud account."""
    distilled: bool = False
    """Whether the model is a distilled student; the ``cost_aware`` ranker prefers it
    while it meets the route's quality floor."""
    evaluation: str = ""
    """The evaluation record (an eval run id) that measured a distilled model's quality
    prior; the catalog refuses a distilled model without one."""
    scores: Mapping[str, float] = field(default_factory=lambda: MappingProxyType({}))
    """Task class → the model's measured quality on it, in ``[0, 1]``; a class it
    carries no score for falls back to ``quality``."""

    def quality_for(self, task_class: str) -> float:
        """Return the model's quality on ``task_class``: its score, else its prior.

        Args:
            task_class: The route (task class) being ranked for.

        Returns:
            The per-class score when the catalog has one, else ``quality``.

        """
        return self.scores.get(task_class, self.quality)

    @property
    def key(self) -> str:
        """The endpoint's catalog-unique key, ``<model_id>@<endpoint>``."""
        return f"{self.model_id}@{self.endpoint}"


@dataclass(frozen=True, slots=True)
class Route:
    """A task class and the models that should serve it."""

    name: str
    """The route's name (a step name serves as that step's default route)."""
    default_model: str
    """The catalog id that serves the route when nothing else decides."""
    preferred: tuple[str, ...] = ()
    """Catalog ids in preference order, after ``default_model``."""
    exemplars: tuple[str, ...] = ()
    """Example utterances a semantic classifier compares a query with."""
    threshold: float = 0.0
    """The classifier confidence below which the step's default route is used."""
    quality_floor: float = 0.0
    """The lowest quality prior a candidate may have for this route."""
    description: str = ""
    """What the task class covers, in a sentence (the LLM teacher's class list)."""
    step_bound: bool = False
    """Whether the step of this name always plans under this route: the classifier is
    not asked (``StepBoundClassifier``). Distinct from an admin's model pin."""


@dataclass(frozen=True, slots=True)
class RoutingPolicy:
    """A tenant's (or workspace's) routing rules."""

    mode: str = "user"
    """Who decides: ``user`` (people choose within policy) or ``overlord`` (the
    planner)."""
    user_override: bool = False
    """In ``overlord`` mode, whether an end user's explicit choice still wins."""
    allow: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    """Step (or ``*``) → the only catalog ids allowed; absent or empty allows all."""
    deny: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    """Step (or ``*``) → catalog ids never used."""
    pins: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    """Step (or ``*``) → the catalog id that serves it directly, skipping the plan."""
    region: str = ""
    """The only region endpoints may run in; empty allows any."""
    zero_retention: bool = False
    """Whether only zero-retention endpoints may serve."""
    allow_off_cloud: bool = False
    """Whether endpoints outside the deployment's cloud account may serve."""
    objective: str = ""
    """The ranker objective when the request names none (``quality``, ``cost``, …)."""
    max_cost_per_request: Decimal | None = None
    """A hard cap on a request's estimated cost, in US dollars."""
    max_latency_ms: int | None = None
    """A hard cap on a candidate's latency prior, in milliseconds."""
    degrade_on_budget: bool = False
    """Whether a near-budget tenant may drop below a route's quality floor."""
    escalate: bool | None = None
    """Whether a low-confidence call starts at a stronger model and a draft may be
    checked (the gateway's ``escalation.enabled``); ``None`` keeps the gateway's."""
    confidence_threshold: float | None = None
    """The plan confidence, in [0, 1], below which a call escalates; ``None`` keeps the
    gateway's."""
    max_escalations: int | None = None
    """Most steps up one call takes; ``None`` keeps the gateway's."""
    check: str | None = None
    """``none`` turns the gateway's draft check off for this tenant; ``overlord`` turns it
    on wherever the gateway configures a check or was given a checker. ``None`` keeps the
    gateway's."""
    stream_policy: str | None = None
    """``passthrough`` or ``buffered`` (hold a stream to check it); ``None`` keeps the
    gateway's."""
    training_contribute: bool = False
    """Whether the tenant's routed requests may become router training samples; off
    unless the tenant opts in."""
    version: int = 0
    """The policy's stored version; a change invalidates the plans cached under the
    previous one."""
    sources: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    """Field name → the scope node whose policy set it (a store's own labels, such as
    ``tenant`` or ``workspace``); a refusal names it. Absent when unknown."""

    def source_of(self, name: str) -> str:
        """Return the scope node that set field ``name``; empty when unknown.

        Args:
            name: A ``RoutingPolicy`` field name.

        Returns:
            The scope node, or ``""``.

        """
        return self.sources.get(name, "")

    def allowed(self, step: str) -> tuple[str, ...]:
        """Return the ids allowed for ``step``: its own list plus ``*``.

        Empty allows all.

        Args:
            step: The pipeline step.

        Returns:
            The ids allowed for ``step`` (its own list plus ``*``).

        """
        return (*self.allow.get("*", ()), *self.allow.get(step, ()))

    def denied(self, step: str) -> tuple[str, ...]:
        """Return the ids denied for ``step`` (its own list plus ``*``).

        Args:
            step: The pipeline step.

        Returns:
            The ids denied for ``step`` (its own list plus ``*``).

        """
        return (*self.deny.get("*", ()), *self.deny.get(step, ()))

    def pin(self, step: str) -> str | None:
        """Return the catalog id pinned for ``step`` (a step pin beats ``*``), if any.

        Args:
            step: The pipeline step.

        Returns:
            The catalog id pinned for ``step`` (a step pin beats ``*``), if any.

        """
        return self.pins.get(step) or self.pins.get("*")


@dataclass(frozen=True, slots=True)
class RouteRequirements:
    """What one call needs from a model (estimated from the request)."""

    prompt_tokens: int = 0
    """Estimated prompt tokens."""
    max_tokens: int = 0
    """Requested output tokens: the most the call may generate (the window check)."""
    expected_output_tokens: int = 0
    """The output tokens a cost estimate prices: a realistic completion, at most
    ``max_tokens``; 0 prices ``max_tokens``."""
    streaming: bool = False
    """Whether the call streams."""
    tools: bool = False
    """Whether the call passes tool definitions."""
    json: bool = False
    """Whether the call needs structured (JSON) output."""
    vision: bool = False
    """Whether the call carries image input."""
    long_context: bool = False
    """Whether the call needs a long context window."""
    reasoning: bool = False
    """Whether the call needs extended reasoning."""

    @property
    def priced_output_tokens(self) -> int:
        """The output tokens a cost estimate (and a cost cap) prices.

        Returns:
            ``expected_output_tokens`` when set, else ``max_tokens``.

        """
        return self.expected_output_tokens or self.max_tokens


class RefusalRule(StrEnum):
    """The rule that removed a call's last candidate model (a refusal's reason)."""

    DATA_POLICY = "data_policy"
    """Residency, zero retention or the off-cloud rule."""
    DENY_LIST = "deny_list"
    """The step's deny list."""
    ALLOW_LIST = "allow_list"
    """The step's allow list."""
    STRANDED_PIN = "stranded_pin"
    """A pinned model the catalog lacks or the policy's other rules remove."""
    COST_CAP = "cost_cap"
    """``max_cost_per_request`` against the call's estimated cost."""
    LATENCY_CAP = "latency_cap"
    """``max_latency_ms`` against a model's latency prior."""
    QUALITY_FLOOR = "quality_floor"
    """The route's quality floor."""


@dataclass(frozen=True, slots=True)
class RankResult:
    """A ranker's ordering of the filtered candidates."""

    ordered: tuple[CatalogEndpointRef, ...]
    """Candidates, best first."""
    rejections: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    """Endpoint key → why the ranker dropped it (``over_cap``, ``quality_floor``)."""
    propensity: float = 1.0
    """The probability this ranker puts ``ordered[0]`` first for this input (1.0 for a
    deterministic ranker; a sampling ranker estimates it)."""
    version: str = ""
    """The ranker (and its prior snapshot) that produced the order."""


@dataclass(frozen=True, slots=True)
class RewardPrior:
    """What one model earned on one task class: its mean reward and the evidence."""

    mean: float
    """The mean reward in ``[0, 1]`` (the offline eval's pass rate, blended with
    served outcomes)."""
    samples: int
    """How many scored calls the mean rests on."""


@dataclass(frozen=True, slots=True)
class RankerPriors:
    """A snapshot of reward priors, by ``(task class, model id)``."""

    version: str
    """The snapshot's version (stamped on every order ranked under it)."""
    rewards: Mapping[tuple[str, str], RewardPrior] = field(
        default_factory=lambda: MappingProxyType({})
    )
    """``(task class, model id)`` → its prior; a pair with no row has no evidence."""


@dataclass(frozen=True, slots=True)
class PlanInput:
    """What a planner plans over."""

    query: str
    """The text the classifier reads (the last user message)."""
    candidates: tuple[CatalogEndpointRef, ...]
    """The endpoints left after the filter, in catalog order."""
    requirements: RouteRequirements = field(default_factory=RouteRequirements)
    """What the call needs."""
    policy: RoutingPolicy = field(default_factory=RoutingPolicy)
    """The tenant's policy (objective, hard caps, quality-floor rules)."""
    embedding: QueryEmbedding | None = None
    """The query's embedding when the caller computed one (the ``distilled`` student
    classifies it)."""


class ReasoningLevel(StrEnum):
    """How much reasoning a plan asks of the model."""

    LOW = "low"
    """Answer directly."""
    MEDIUM = "medium"
    """The model's default (the plan's default)."""
    HIGH = "high"
    """Think it through (extended reasoning where the model supports it)."""


class ContextStrategy(StrEnum):
    """How much retrieved context a plan sends."""

    FULL = "full"
    """Every retrieved passage (the default)."""
    TRIMMED = "trimmed"
    """The most relevant passages only."""
    MINIMAL = "minimal"
    """The least context that can answer."""


@dataclass(frozen=True, slots=True)
class PlanRequirements:
    """What a planner decided the task needs from a model."""

    tools: bool = False
    """Tool calling."""
    json: bool = False
    """Structured (JSON) output."""
    vision: bool = False
    """Image input."""
    long_context: bool = False
    """A long context window."""
    reasoning: bool = False
    """Extended reasoning."""

    def names(self) -> tuple[str, ...]:
        """Return the names of the needs that are set, in ``NEEDS`` order.

        Returns:
            The set needs (``tools``, ``json``, ``vision``, ``long_context``,
            ``reasoning``).

        """
        flags = (self.tools, self.json, self.vision, self.long_context, self.reasoning)
        return tuple(need for need, flag in zip(NEEDS, flags, strict=True) if flag)


@dataclass(frozen=True, slots=True)
class Classification:
    """A classifier's answer."""

    route: str
    """The chosen route's name."""
    confidence: float
    """The confidence in ``route`` (1.0 for a rule-based choice)."""
    degraded: bool = False
    """Whether the classifier fell back to the default route because it failed."""
    complexity: str = ComplexityLevel.MEDIUM
    """How hard the task is (``ComplexityLevel``); the local planner maps it to a
    reasoning level."""
    requirements: PlanRequirements = field(default_factory=PlanRequirements)
    """The needs the classifier predicted; the filter drops a candidate that lacks one."""
    margin: float | None = None
    """The gap between the best and second-best class's confidence; ``None`` when the
    classifier does not rank classes."""
    shadow: ShadowClassification | None = None
    """A shadow artifact's verdict on the same request, recorded and never acted on."""
    teacher_pending: bool = False
    """Whether a teacher is still labelling the request (the plan is provisional)."""
    classifier: str = field(default="", compare=False)
    """Which classifier answered inline (``embedding``, ``distilled``, …); reporting
    only, so two answers that differ only here are equal."""
    version: str = field(default="", compare=False)
    """The artifact version that answered (``distilled``); reporting only."""

    def classifier_version(self) -> str:
        """Return the classifier and its artifact version, as recorded on a decision.

        Returns:
            ``<classifier>@<version>`` with an artifact, else the classifier's name.

        """
        return f"{self.classifier}@{self.version}" if self.version else self.classifier

    def reasoning_level(self) -> ReasoningLevel:
        """Return the reasoning level this answer calls for.

        Returns:
            ``high`` for a high-complexity task or a reasoning need, ``low`` for a
            low-complexity one, else ``medium``.

        """
        if self.requirements.reasoning or self.complexity == ComplexityLevel.HIGH:
            return ReasoningLevel.HIGH
        if self.complexity == ComplexityLevel.LOW:
            return ReasoningLevel.LOW
        return ReasoningLevel.MEDIUM


@dataclass(frozen=True, slots=True)
class Plan:
    """A planner's answer: the endpoints to try, in order, and why."""

    route: str
    """The chosen route's name."""
    confidence: float
    """The classifier's confidence in ``route``."""
    ordered: tuple[CatalogEndpointRef, ...]
    """The endpoints to try, best first."""
    decider: str = "local"
    """Who planned: ``local`` or ``overlord``."""
    reason: str = ""
    """Why (``planned``, ``classifier_degraded``, ``planner_fail_open``, …)."""
    rejections: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    """Endpoint key → why the planner's ranker dropped it."""
    reasoning_level: ReasoningLevel = ReasoningLevel.MEDIUM
    """How much reasoning to ask of a model that takes a reasoning level."""
    context_strategy: ContextStrategy = ContextStrategy.FULL
    """How much conversation history to send."""
    tools: tuple[str, ...] | None = None
    """The tool names the call may use; ``None`` leaves the step's tools as they are."""
    max_cost_usd: Decimal | None = None
    """A per-call cost ceiling the plan imposes (it only ever tightens the policy's)."""
    max_latency_ms: int | None = None
    """A latency ceiling the plan imposes (it only ever tightens the policy's)."""
    escalate: bool = False
    """Whether the planner asks to start at a stronger model."""
    escalation_reason: str = ""
    """Why the planner asked to escalate."""
    requirements: PlanRequirements = field(default_factory=PlanRequirements)
    """What the planner decided the task needs."""
    teacher_pending: bool = False
    """Whether the plan is provisional (a teacher is still labelling the request); a
    provisional plan is served but never cached."""
    shadow_classification: ShadowClassification | None = None
    """The shadow artifact's verdict, carried for the decision record only."""
    selection_propensity: float = 1.0
    """The ranker's probability of putting the first endpoint first (1.0 when no
    sampling ranker decided)."""
    ranker_version: str = ""
    """The ranker that ordered the endpoints."""
    classifier_version: str = ""
    """The classifier (and its artifact version) that chose the route."""


@dataclass(frozen=True, slots=True)
class RoutingPlan:
    """A remote planner's answer; every field is defaulted.

    It mirrors the overlord's ``RoutingPlan``.

    Model ids are catalog ids (``provider/model``) drawn only from the request's
    candidates; the gateway re-checks that and maps them onto the offered endpoints.
    """

    task_class: str = ""
    """The task class (route) the planner saw."""
    complexity: str = ""
    """The planner's complexity estimate."""
    requirements: PlanRequirements = field(default_factory=PlanRequirements)
    """What the task needs."""
    model_id: str = ""
    """The model to try first."""
    fallback_model_ids: tuple[str, ...] = ()
    """The models to fail over to, in order."""
    reasoning_level: ReasoningLevel = ReasoningLevel.MEDIUM
    """How much reasoning to ask for."""
    context_strategy: ContextStrategy = ContextStrategy.FULL
    """How much context to send."""
    tools: tuple[str, ...] = ()
    """The tool names the call may use."""
    max_cost_usd: Decimal | None = None
    """A per-call cost ceiling the plan imposes, if any."""
    max_latency_ms: int | None = None
    """A latency ceiling the plan imposes, if any."""
    confidence: float = 0.0
    """The planner's confidence in the plan."""
    escalate: bool = False
    """Whether the plan escalates to a stronger model."""
    escalation_reason: str = ""
    """Why it escalated."""
    stickiness_key: str = ""
    """Keeps a conversation on one model across turns."""
    planner_version: str = ""
    """The planner build that produced the plan."""
    teacher_pending: bool = False
    """Whether the plan is provisional: the planner's inline classifier was unsure and a
    teacher is still labelling the request."""
    shadow_classification: ShadowClassification | None = None
    """The shadow artifact's verdict, carried for the decision record only."""
    selection_propensity: float = 1.0
    """The ranker's probability of putting the first endpoint first (1.0 when no
    sampling ranker decided)."""
    ranker_version: str = ""
    """The ranker that ordered the endpoints."""
    classifier_version: str = ""
    """The classifier (and its artifact version) that chose the route."""


@dataclass(frozen=True, slots=True)
class CheckVerdict:
    """A route checker's verdict on a draft answer."""

    ok: bool
    """Whether the draft may be sent."""
    confidence: float = 0.0
    """The checker's confidence in its verdict."""
    reason: str = ""
    """Why (coded, never the draft)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PlanRequest:
    """What the gateway sends a remote planner (the transport maps it to the wire)."""

    org_id: str
    """The verified tenant."""
    workspace_id: str
    """The verified workspace."""
    step: str
    """The pipeline step (``rewrite``, ``generate``, …)."""
    query: str
    """The text to plan for (the last user message)."""
    candidates: tuple[CatalogEndpointRef, ...]
    """The endpoints the filter left (capabilities and priors included)."""
    requirements: RouteRequirements
    """What the call needs."""
    policy: RoutingPolicy
    """The tenant's routing policy."""
    conversation_id: str = ""
    """The conversation, for stickiness (empty until conversations are threaded)."""
    team_id: str = ""
    """The team the call is charged to (empty when the caller has none); attribution
    only."""
    user_id: str = ""
    """The end user making the call (empty for a system call); attribution only."""
    query_embedding: tuple[float, ...] | None = None
    """The query's embedding, when the caller computed one (the distilled classifier
    reads it instead of embedding the query again)."""
    embedding_model_id: str = ""
    """The model that computed ``query_embedding``."""


PLAN_KEY_PREFIX = "routed:plan:"
"""The key prefix of a conversation's sticky plan in a ``RoutePlanCache``."""

HINT_KEY_PREFIX = "overlord:hint:"
"""The key prefix of a conversation's class hint (the Overlord's) in a
``RoutePlanCache``; disjoint from ``PLAN_KEY_PREFIX``."""


def requirements_hash(requirements: RouteRequirements) -> str:
    """Return the SHA-256 of the call's capability needs, as canonical JSON.

    Only what changes which models qualify is hashed (streaming and the needs); the
    prompt size changes every turn and would keep a conversation from ever being sticky.
    A need beyond ``tools`` is hashed only when set, so a key from before the needs
    existed stays the same.

    Args:
        requirements: What the call needs.

    Returns:
        The hex digest.

    """
    needs: dict[str, bool] = {
        "streaming": requirements.streaming,
        "tools": requirements.tools,
    }
    optional = {
        "json": requirements.json,
        "vision": requirements.vision,
        "long_context": requirements.long_context,
        "reasoning": requirements.reasoning,
    }
    needs.update({need: True for need, wanted in optional.items() if wanted})
    canonical = json.dumps(
        needs,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class PlanCacheKey:
    """Where a conversation's sticky plan is cached; a change to any part re-plans."""

    org_id: str
    """The verified tenant."""
    workspace_id: str
    """The verified workspace."""
    conversation_id: str
    """The conversation the plan sticks to."""
    task_class: str
    """The route the call was classified into."""
    requirements_hash: str
    """``requirements_hash`` of the call's needs."""
    policy_version: int
    """The routing policy's version (a mode, pin or rule change moves it)."""

    @property
    def scope(self) -> str:
        """The invalidation scope the key belongs to (its organization)."""
        return self.org_id

    def render(self) -> str:
        """Return the key's storage string.

        Returns:
            ``routed:plan:<org>:<workspace>:<conversation>:<class>:<hash>:<version>``.

        """
        parts = (
            self.org_id,
            self.workspace_id,
            self.conversation_id,
            self.task_class,
            self.requirements_hash,
            str(self.policy_version),
        )
        return PLAN_KEY_PREFIX + ":".join(parts)


@dataclass(frozen=True, slots=True)
class ConversationHintKey:
    """Where the Overlord keeps a conversation's class hint (its own prefix)."""

    org_id: str
    """The verified tenant."""
    conversation_id: str
    """The conversation the hint belongs to."""

    @property
    def scope(self) -> str:
        """The invalidation scope the key belongs to (its organization)."""
        return self.org_id

    def render(self) -> str:
        """Return the key's storage string.

        Returns:
            ``overlord:hint:<org>:<conversation>``.

        """
        return f"{HINT_KEY_PREFIX}{self.org_id}:{self.conversation_id}"


@dataclass(frozen=True, slots=True)
class StickyPlan:
    """A cached plan: its endpoints by key and its directives, never its candidates.

    The gateway maps the keys back onto the current filtered candidates, so a cached plan
    can never serve an endpoint the policy now refuses. An Overlord class hint is a
    ``StickyPlan`` with only ``route`` set.
    """

    route: str
    """The task class the plan was made for."""
    endpoints: tuple[str, ...] = ()
    """The planned endpoint keys (``<model_id>@<endpoint>``), best first."""
    confidence: float = 0.0
    """The plan's confidence."""
    decider: str = "local"
    """Who made the plan."""
    reasoning_level: ReasoningLevel = ReasoningLevel.MEDIUM
    """The plan's reasoning level."""
    context_strategy: ContextStrategy = ContextStrategy.FULL
    """The plan's context strategy."""
    tools: tuple[str, ...] | None = None
    """The plan's tools (``None``: unrestricted)."""
    max_cost_usd: Decimal | None = None
    """The plan's cost ceiling."""
    max_latency_ms: int | None = None
    """The plan's latency ceiling."""

    @classmethod
    def of(cls, plan: Plan) -> StickyPlan:
        """Return the cacheable part of ``plan``.

        Args:
            plan: A served plan.

        Returns:
            Its endpoints by key and its directives.

        """
        return cls(
            route=plan.route,
            endpoints=tuple(ref.key for ref in plan.ordered),
            confidence=plan.confidence,
            decider=plan.decider,
            reasoning_level=plan.reasoning_level,
            context_strategy=plan.context_strategy,
            tools=plan.tools,
            max_cost_usd=plan.max_cost_usd,
            max_latency_ms=plan.max_latency_ms,
        )

    def to_json(self) -> bytes:
        """Return the plan as JSON (a ``Decimal`` as a string).

        Returns:
            The UTF-8 JSON document.

        """
        doc = {
            "route": self.route,
            "endpoints": list(self.endpoints),
            "confidence": self.confidence,
            "decider": self.decider,
            "reasoning_level": str(self.reasoning_level),
            "context_strategy": str(self.context_strategy),
            "tools": None if self.tools is None else list(self.tools),
            "max_cost_usd": None if self.max_cost_usd is None else str(self.max_cost_usd),
            "max_latency_ms": self.max_latency_ms,
        }
        return json.dumps(doc, sort_keys=True).encode()

    @classmethod
    def from_json(cls, raw: bytes) -> StickyPlan:
        """Return the plan ``to_json`` wrote.

        Args:
            raw: The stored document.

        Returns:
            The plan.

        Raises:
            AppError: ``INVALID_INPUT`` when the document is not a stored plan.

        """
        try:
            doc = cast("dict[str, object]", json.loads(raw))
            tools = cast("list[str] | None", doc["tools"])
            cost = cast("str | None", doc["max_cost_usd"])
            latency = cast("int | None", doc["max_latency_ms"])
            return cls(
                route=str(doc["route"]),
                endpoints=tuple(str(e) for e in cast("list[object]", doc["endpoints"])),
                confidence=float(cast("float", doc["confidence"])),
                decider=str(doc["decider"]),
                reasoning_level=ReasoningLevel(str(doc["reasoning_level"])),
                context_strategy=ContextStrategy(str(doc["context_strategy"])),
                tools=None if tools is None else tuple(str(t) for t in tools),
                max_cost_usd=None if cost is None else Decimal(cost),
                max_latency_ms=None if latency is None else int(latency),
            )
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            msg = "stored routing plan is malformed"
            raise AppError(ErrorCode.INVALID_INPUT, msg) from exc
