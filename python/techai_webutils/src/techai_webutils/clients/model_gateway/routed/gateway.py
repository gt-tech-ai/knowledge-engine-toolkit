"""``RoutedGateway`` — per-request routing over a model catalog: filter → plan → execute.

1. **Filter** (deterministic): capability, data policy, deny and allow lists, and an
   explicit choice (the end user's, or a pin) — see ``filter.py``.
2. **Plan**: a direct choice skips it; otherwise the configured ``RoutePlanner``
   (``local``: classify, then rank) orders the survivors. A ``routed.shadow`` planner
   plans the same input in the background (``shadow.py``) and is never served.
3. **Execute**: ``ChainExecutor`` walks the plan — bounded attempts, a breaker per
   endpoint, failover on transient errors only (``executor.py``). Each distinct endpoint's
   provider is built once through the injected ``provider_factory`` and reused; closing
   the gateway drains the shadow and closes them.

The plan's directives are applied per call (``directives.py``): its context strategy trims
the history, its reasoning level reaches a reasoning endpoint, and its caps only tighten
the policy's. With ``escalation.enabled`` an unsure or flagged plan starts one step up
(``escalation.py``; ``routed_escalations_total{stage,reason}``), and with a ``check`` the
draft goes to the injected ``RouteChecker`` (``check/``) before it is sent: a rejection
re-runs once one step up; a stream is checked only under ``stream_policy: buffered``.
With a plan cache other than ``noop`` the live planner is wrapped in
``StickyRoutePlanner`` (``sticky.py``), and a call that saw a failed or breaker-open
endpoint invalidates its org's plans (``routed_plan_cache_total{result=invalidated}``).

Request context comes from the injected ``context_provider``; the prompt size is estimated
as characters / 4 (``calls.py``). Every served call finalizes a ``RouteDecision`` (a
stream, once fully consumed): attempts, served endpoint, tokens, estimated and actual cost
(from the injected price table). The decision is readable through
``current_route_decision()``, stamped on a ``route.decision`` span and handed to the
injected ``RouteDecisionSink``; a sink failure is counted
(``route_decision_sink_failures_total``), never raised.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from time import monotonic
from typing import TYPE_CHECKING, Self, cast, final, override

from opentelemetry import trace

from techai_webutils.clients.model_gateway.routed.adaptive import (
    ESCALATED,
    AdaptiveExecution,
    adaptive_settings,
)
from techai_webutils.clients.model_gateway.routed.calls import (
    OUTCOME_ESCALATED,
    OUTCOME_FAILED,
    OUTCOME_OK,
    plan_decision,
    query_of,
    recorded,
    replay,
    requirements_of,
    shadow_decision,
)
from techai_webutils.clients.model_gateway.routed.catalog import (
    ModelCatalog,
    parse_routes,
    parse_tiers,
)
from techai_webutils.clients.model_gateway.routed.classifier import (
    route_classifier_from_config,
)
from techai_webutils.clients.model_gateway.routed.dependencies import (
    RoutedGatewayConfigDependencies,
    RoutedGatewayDependencies,
)
from techai_webutils.clients.model_gateway.routed.directives import (
    endpoint_config,
    trim_history,
)
from techai_webutils.clients.model_gateway.routed.executor import ChainExecutor
from techai_webutils.clients.model_gateway.routed.filter import filter_candidates
from techai_webutils.clients.model_gateway.routed.plan_cache import (
    PlanCacheKind,
    plan_cache_from_config,
)
from techai_webutils.clients.model_gateway.routed.plan_cache.builder import (
    PLAN_CACHE_METRIC,
)
from techai_webutils.clients.model_gateway.routed.planner import route_planner_from_config
from techai_webutils.clients.model_gateway.routed.planner.builder import (
    RoutePlannerDependencies,
)
from techai_webutils.clients.model_gateway.routed.policy_store import (
    routing_policy_store_from_config,
)
from techai_webutils.clients.model_gateway.routed.ranker import (
    CandidateRankerKind,
    candidate_ranker_from_config,
)
from techai_webutils.clients.model_gateway.routed.shadow import ShadowRouter
from techai_webutils.clients.model_gateway.routed.sink import (
    route_decision_sink_from_config,
)
from techai_webutils.clients.model_gateway.routed.sticky import (
    STICKY,
    StickyRoutePlanner,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.model_gateway import (
    ModelGateway,
    RouteDecision,
    set_route_decision,
)
from techai_webutils.core.interfaces.routing import CommittedPolicyStore
from techai_webutils.core.types.routing import Plan, PlanInput, RouteRequirements
from techai_webutils.foundation.logger import get_logger
from techai_webutils.foundation.tokens.cost import estimate_cost, price_basis_of

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping
    from decimal import Decimal

    from techai_webutils.clients.model_gateway.routed.config import RoutedConfig
    from techai_webutils.clients.model_gateway.routed.settings import EscalationSettings
    from techai_webutils.core.interfaces.llm import (
        LLMConfig,
        LLMMessage,
        LLMProvider,
        LLMResponse,
        StreamUsage,
    )
    from techai_webutils.core.interfaces.metrics import MetricCounter
    from techai_webutils.core.interfaces.model_gateway import (
        RouteAttempt,
        RouteContext,
    )
    from techai_webutils.core.interfaces.routing import (
        RouteClassifier,
        RoutePlanCache,
        RoutePlanner,
    )
    from techai_webutils.core.types.routing import CatalogEndpointRef, RoutingPolicy

logger = get_logger(__name__)

_TRACER = trace.get_tracer(__name__)
"""Emits the ``route.decision`` span."""


@dataclass(frozen=True, slots=True)
class _Routed:
    """A routed call before it runs: where it goes, why, and under which plan."""

    ordered: tuple[CatalogEndpointRef, ...]
    """The endpoints to try, in order (escalated when the decision says so)."""
    decision: RouteDecision
    """The pending decision."""
    plan: Plan
    """The plan whose directives apply (a neutral one for a direct choice)."""
    requirements: RouteRequirements
    """What the call needs."""
    started: float
    """The clock reading when planning began (``monotonic``, seconds)."""
    escalation: EscalationSettings
    """The escalation settings the call runs under (the policy's overrides applied)."""


@dataclass(frozen=True, slots=True)
class _Served:
    """How a routed call ended."""

    decision: RouteDecision
    """The decision so far (its check verdict and escalation included)."""
    attempts: tuple[RouteAttempt, ...]
    """The endpoints tried."""
    endpoint: CatalogEndpointRef | None
    """The endpoint that served the call; ``None`` when none did."""
    usage: tuple[int, int] = (0, 0)
    """The input and output token counts."""
    outcome: str = OUTCOME_OK
    """``ok``, ``failed`` or ``cancelled`` (``escalated`` derives from the decision)."""
    ttft_ms: int | None = None
    """Milliseconds from planning to a stream's first item."""


def _ms(since: float) -> int:
    """Return the whole milliseconds from ``since`` to now.

    Args:
        since: A ``monotonic`` reading.

    Returns:
        The elapsed milliseconds.

    """
    return round((monotonic() - since) * 1000)


@final
class RoutedGateway(ModelGateway):
    """A gateway that chooses, per request, which catalog endpoint serves."""

    def __init__(self, options: RoutedGatewayDependencies) -> None:
        """Bind the parsed catalog, routes, stages and collaborators.

        Args:
            options: The parsed catalog, routes, stages and collaborators.

        """
        self._catalog = options.catalog
        self._routes = options.routes
        self._default_route = options.default_route
        self._policies = options.policy_store
        # Resolved once: a runtime Protocol check per routed call would cost a static
        # attribute lookup per member on the hot path.
        self._committed: CommittedPolicyStore | None = (
            options.policy_store
            if isinstance(options.policy_store, CommittedPolicyStore)
            else None
        )
        self._planner = options.planner
        self._provider_factory = options.provider_factory
        self._context = options.context_provider
        self._executor = options.executor or ChainExecutor(metrics=options.metrics)
        self._sink = options.sink or route_decision_sink_from_config({})
        self._prices = options.prices
        self._classifiers = tuple(options.classifiers)
        self._providers: dict[str, LLMProvider] = {}
        self._sink_failures: MetricCounter | None = None
        if options.metrics is not None:
            self._sink_failures = options.metrics.counter(
                "route_decision_sink_failures_total",
                "Route decisions the sink failed to take (counted, never raised).",
            )
        self._shadow: ShadowRouter | None = None
        if options.shadow_planner is not None:
            self._shadow = ShadowRouter(
                options.shadow_planner,
                shadow_decision,
                self._publish,
                cost=self._request_cost,
            )
        self._expected_output_tokens = options.expected_output_tokens
        self._adaptive = AdaptiveExecution(
            options.escalation,
            checker=options.checker,
            plan_cache=options.plan_cache,
            metrics=options.metrics,
        )

    @classmethod
    def from_config(
        cls, config: RoutedConfig, options: RoutedGatewayConfigDependencies
    ) -> RoutedGateway:
        """Parse and validate ``config`` and build its stages (no provider is built yet).

        A given ``policy_store`` (e.g. one refreshed from a database) replaces the store
        ``config.policy_store`` describes.

        A callee raises ``AppValueError``: ``INVALID_INPUT`` for an unknown stage kind.

        Args:
            config: The routed gateway's config.
            options: The collaborators the stages need.

        Returns:
            The gateway.

        Raises:
            AppError: ``INVALID_INPUT`` for a defective catalog, route, policy,
                escalation or plan-cache block, or a stage missing a collaborator it needs
                (an ``overlord`` check without a checker included).

        """
        escalation, cache_settings = adaptive_settings(config)
        if escalation.check != "none" and options.checker is None:
            msg = f"escalation check {escalation.check!r} requires a checker"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        catalog = ModelCatalog.from_mapping(config.catalog, priced_ids=options.priced_ids)
        tiers = parse_tiers(
            config.tiers,
            catalog,
            withheld=options.withheld_ids,
            priced_ids=options.priced_ids,
        )
        routes = parse_routes(config.routes, catalog, tiers)
        if config.default_route and config.default_route not in routes:
            msg = f"default route {config.default_route!r} is not a configured route"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        classifiers: list[RouteClassifier] = []

        def planner_for(stages: Mapping[str, Mapping[str, object]]) -> RoutePlanner:
            classifier = route_classifier_from_config(
                stages.get("classifier", config.classifier),
                route_names=frozenset(routes),
                default_route=config.default_route,
                routes=routes,
                embedding=options.embedding,
            )
            classifiers.append(classifier)
            ranker_raw = stages.get("ranker", config.ranker)
            if (
                ranker_raw.get("kind") == CandidateRankerKind.COST_AWARE
                and options.prices is None
            ):
                # The gateway ranks with the one table it boots with; none fails the boot.
                msg = "cost_aware ranker requires a price table"
                raise AppError(ErrorCode.INVALID_INPUT, msg)
            ranker = candidate_ranker_from_config(
                ranker_raw,
                prices=options.prices,
                ledger=options.ledger,
                default_slo=config.default_slo,
            )
            return route_planner_from_config(
                stages.get("planner", config.planner),
                options=RoutePlannerDependencies(
                    classifier=classifier,
                    ranker=ranker,
                    routes=routes,
                    planner_deps=options.planner_deps,
                    metrics=options.metrics,
                ),
            )

        planner = planner_for({})
        plan_cache: RoutePlanCache | None = None
        if cache_settings.kind != PlanCacheKind.NOOP:
            plan_cache = plan_cache_from_config(
                cache_settings, cache=options.cache, metrics=options.metrics
            )
            counter = (
                None
                if options.metrics is None
                else options.metrics.counter(
                    PLAN_CACHE_METRIC, "Sticky-plan cache results.", ["result"]
                )
            )
            planner = StickyRoutePlanner(
                planner, classifier=classifiers[0], cache=plan_cache, counter=counter
            )
        shadow = (
            planner_for(cast("Mapping[str, Mapping[str, object]]", config.shadow))
            if config.shadow is not None
            else None
        )
        return cls(
            options=RoutedGatewayDependencies(
                catalog=catalog,
                routes=routes,
                default_route=config.default_route,
                policy_store=options.policy_store
                or routing_policy_store_from_config(config.policy_store),
                planner=planner,
                provider_factory=options.provider_factory,
                context_provider=options.context_provider,
                executor=ChainExecutor(
                    config.max_attempts,
                    failure_threshold=config.breaker_failures,
                    recovery_timeout=config.breaker_recovery_s,
                    metrics=options.metrics,
                ),
                sink=route_decision_sink_from_config(config.sink, facts=options.facts),
                prices=options.prices,
                shadow_planner=shadow,
                classifiers=classifiers,
                metrics=options.metrics,
                escalation=escalation,
                checker=options.checker,
                plan_cache=plan_cache,
                expected_output_tokens=config.expected_output_tokens,
            )
        )

    def _provider(self, ref: CatalogEndpointRef) -> LLMProvider:
        """Return ``ref``'s provider, building it on first use.

        Args:
            ref: The endpoint.

        Returns:
            ``ref``'s provider, building it on first use.

        """
        provider = self._providers.get(ref.key)
        if provider is None:
            provider = self._provider_factory(self._catalog.llm_config(ref))
            self._providers[ref.key] = provider
        return provider

    @property
    def wrapped_provider(self) -> LLMProvider:
        """The catalog's first endpoint's provider.

        It identifies the provider family for spans.
        """
        return self._provider(self._catalog.refs[0])

    def _request_cost(self, model_id: str, req: RouteRequirements) -> Decimal | None:
        """Return the priced cost of a request's estimated tokens on ``model_id``.

        Args:
            model_id: The model the request would be served by.
            req: The request's requirements, carrying its prompt and answer token sizes.

        Returns:
            The priced cost, or ``None`` when unpriced.

        """
        return self._cost(model_id, req.prompt_tokens, req.priced_output_tokens)

    def _cost(
        self, model_id: str, input_tokens: int, output_tokens: int
    ) -> Decimal | None:
        """Return the priced cost of the tokens on ``model_id`` (``None`` when unpriced).

        Args:
            model_id: The served model.
            input_tokens: The prompt's tokens.
            output_tokens: The answer's tokens.

        Returns:
            The priced cost of the tokens on ``model_id``.

        """
        if self._prices is None:
            return None
        return estimate_cost(
            model_id, self._prices, input_tokens=input_tokens, output_tokens=output_tokens
        )

    def _price_basis(self, model_id: str) -> str:
        """Return the basis of ``model_id``'s price (empty when unpriced).

        Args:
            model_id: The served model.

        Returns:
            The basis of ``model_id``'s price (empty when unpriced).

        """
        if self._prices is None:
            return ""
        return price_basis_of(model_id, self._prices) or ""

    async def _decide(
        self, ctx: RouteContext, query: str, req: RouteRequirements
    ) -> _Routed:
        """Filter and plan ``ctx``'s request, then apply the plan's caps and escalation.

        Args:
            ctx: The call's route context.
            query: The query the classifier reads.
            req: What the call needs.

        Returns:
            The endpoints to try, the pending decision and the plan whose directives
            apply.

        Raises:
            AppError: ``FORBIDDEN`` when the routing plan left no endpoint.

        """
        started = monotonic()
        policy, policy_commit = self._policy_of(ctx)
        escalation = self._adaptive.settings_for(policy)
        filtered = filter_candidates(self._catalog.refs, policy, ctx, req)
        rejections = dict(filtered.rejections)
        route_input = PlanInput(
            query=query, candidates=filtered.kept, requirements=req, policy=policy
        )
        if filtered.direct_model is not None:
            reason = "pinned" if filtered.decider == "admin_pin" else "user_choice"
            plan = Plan(route="", confidence=1.0, ordered=filtered.kept, reason=reason)
            decision = plan_decision(plan, rejections, policy.mode)
            if decision is not None:
                decision = replace(decision, route="", decider=filtered.decider)
        else:
            plan = self._adaptive.escalated(
                await self._planner.plan(ctx, route_input),
                lambda key: self._cost(
                    key.rsplit("@", 1)[0], req.prompt_tokens, req.priced_output_tokens
                ),
                self._catalog.refs,
                escalation,
            )
            decision = plan_decision(plan, rejections, policy.mode)
        if decision is None:
            raise AppError(ErrorCode.FORBIDDEN, "routing plan left no endpoint")
        decision = replace(
            decision,
            escalated=plan.reason == ESCALATED,
            escalation_reason=plan.escalation_reason,
            sticky=plan.reason == STICKY,
            policy_commit=policy_commit,
            estimated_cost=self._cost(
                decision.model_id, req.prompt_tokens, req.priced_output_tokens
            ),
        )
        if self._shadow is not None and filtered.direct_model is None:
            self._shadow.submit(ctx, route_input, rejections, decision)
        return _Routed(plan.ordered, decision, plan, req, started, escalation)

    def _policy_of(self, ctx: RouteContext) -> tuple[RoutingPolicy, str]:
        """Return ``ctx``'s policy and the commit it was stored at.

        A store that is a ``CommittedPolicyStore`` (resolved once, at construction)
        answers both from one snapshot; any other store names no commit.

        Args:
            ctx: The call's route context.

        Returns:
            The policy, and its commit (``""`` when the store names none).

        """
        if self._committed is not None:
            return self._committed.policy_with_commit(ctx.tenant_id, ctx.workspace_id)
        return self._policies.policy(ctx.tenant_id, ctx.workspace_id), ""

    def _publish(self, decision: RouteDecision, ctx: RouteContext) -> None:
        """Hand ``decision`` to the sink; count, never raise, a failure.

        Args:
            decision: The route decision.
            ctx: The call's route context.

        """
        try:
            self._sink.record(decision, ctx)
        except Exception:
            logger.exception("publish failed")
            if self._sink_failures is not None:
                self._sink_failures.inc()

    def _finalize(self, ctx: RouteContext, routed: _Routed, served: _Served) -> None:
        """Complete the decision with how the call ended and publish it.

        Args:
            ctx: The call's route context.
            routed: The routed call (its plan, candidates and start time).
            served: The endpoint that served it (if any), its usage and outcome.

        """
        decision, endpoint = served.decision, served.endpoint
        input_tokens, output_tokens = served.usage
        outcome = served.outcome
        if outcome == OUTCOME_OK and decision.escalated:
            outcome = OUTCOME_ESCALATED
        final = replace(
            decision,
            attempts=served.attempts,
            tokens=input_tokens + output_tokens,
            tokens_in=input_tokens,
            tokens_out=output_tokens,
            ttft_ms=served.ttft_ms,
            latency_ms=_ms(routed.started),
            outcome=outcome,
        )
        if endpoint is not None:
            failover = (
                bool(decision.candidates) and endpoint.key != decision.candidates[0]
            )
            final = replace(
                final,
                model_id=endpoint.model_id,
                endpoint=endpoint.endpoint,
                reason="failover" if failover else decision.reason,
                served_rank=(
                    decision.candidates.index(endpoint.key)
                    if endpoint.key in decision.candidates
                    else 0
                ),
                actual_cost=self._cost(endpoint.model_id, input_tokens, output_tokens),
                endpoint_model=self._catalog.llm_config(endpoint).model,
                price_basis=self._price_basis(endpoint.model_id),
            )
        set_route_decision(final)
        _trace(final)
        self._publish(final, ctx)

    async def _plan_call(
        self, messages: list[LLMMessage], config: LLMConfig | None, *, streaming: bool
    ) -> tuple[RouteContext, _Routed]:
        """Return the request context and the routed call.

        Args:
            messages: The conversation.
            config: Per-call settings; ``None`` uses the defaults.
            streaming: Whether the call streams.

        Returns:
            The request context and the routed call.

        """
        ctx = self._context()
        req = requirements_of(
            messages,
            config,
            streaming=streaming,
            expected_output_tokens=self._expected_output_tokens,
        )
        return ctx, await self._decide(ctx, query_of(messages), req)

    @override
    async def resolve(self, ctx: RouteContext) -> LLMProvider:
        """Return the provider the first endpoint of ``ctx``'s plan uses.

        Args:
            ctx: The request's routing context (step, tenant, SLO).

        Returns:
            The provider the first endpoint of ``ctx``'s plan uses.

        """
        routed = await self._decide(ctx, "", RouteRequirements())
        return self._provider(routed.ordered[0])

    @override
    async def complete(
        self, messages: list[LLMMessage], config: LLMConfig | None = None
    ) -> LLMResponse:
        """Route, complete down the planned chain, then check the draft when configured.

        Args:
            messages: The conversation so far, oldest first.
            config: Per-call settings (model, temperature, token limit); ``None`` uses the
                provider's defaults.

        Returns:
            The completion (a re-run's, when the check rejected the first draft).

        Raises:
            AppError: The first permanent error, or ``UNAVAILABLE`` when every endpoint
                failed; the decision is recorded as ``failed`` first.

        """
        ctx, routed = await self._plan_call(messages, config, streaming=False)
        sent = trim_history(messages, routed.plan.context_strategy)

        async def call(provider: LLMProvider, ref: CatalogEndpointRef) -> LLMResponse:
            """Complete the trimmed messages on one endpoint.

            The call runs at the plan's reasoning level.

            Args:
                provider: The endpoint's provider.
                ref: The catalog endpoint to call.

            Returns:
                The provider's response.

            """
            level = routed.plan.reasoning_level
            return await provider.complete(sent, endpoint_config(config, ref, level))

        try:
            response, attempts, served = await self._executor.complete(
                routed.ordered, self._provider, call
            )
        except AppError:
            failed = _Served(routed.decision, (), None, outcome=OUTCOME_FAILED)
            self._finalize(ctx, routed, failed)
            raise
        decision = routed.decision
        check = self._adaptive.check_for(routed.escalation)
        if check is not None:
            draft = response.content
            verdict = await check.verdict(routed.plan, routed.requirements, draft)
            decision = replace(decision, check_verdict=str(verdict))
            chain = self._adaptive.rerun(
                routed.ordered, decision, served, verdict, routed.escalation
            )
            if chain:
                try:
                    response, more, served = await self._executor.complete(
                        chain, self._provider, call
                    )
                    attempts = (*attempts, *more)
                    decision = self._adaptive.rerun_decision(decision)
                except AppError as exc:
                    logger.warning("check re-run failed", error_code=str(exc.code))
        await self._adaptive.after(ctx.tenant_id, attempts)
        usage = (response.input_tokens, response.output_tokens)
        self._finalize(ctx, routed, _Served(decision, attempts, served, usage))
        return response

    async def _stream(
        self, messages: list[LLMMessage], config: LLMConfig | None, *, text_only: bool
    ) -> AsyncIterator[str | StreamUsage]:
        """Route, open a stream down the chain, and finalize once it is consumed.

        Under ``stream_policy: buffered`` with a check, the stream is read whole and its
        text checked before any of it is returned; a rejection re-runs it one step up.

        Args:
            messages: The conversation.
            config: Per-call settings; ``None`` uses the defaults.
            text_only: Whether to drop the ``StreamUsage`` item.

        Returns:
            The stream, finalized once consumed.

        Raises:
            AppError: The first permanent error, or ``UNAVAILABLE`` when no endpoint
                opened the stream; the decision is recorded as ``failed`` first.

        """
        ctx, routed = await self._plan_call(messages, config, streaming=True)
        sent = trim_history(messages, routed.plan.context_strategy)

        async def open_stream(
            provider: LLMProvider, ref: CatalogEndpointRef
        ) -> AsyncIterator[str | StreamUsage]:
            level = routed.plan.reasoning_level
            return await provider.stream_with_usage(
                sent, endpoint_config(config, ref, level)
            )

        try:
            items, attempts, served = await self._executor.stream(
                routed.ordered, self._provider, open_stream
            )
        except AppError:
            failed = _Served(routed.decision, (), None, outcome=OUTCOME_FAILED)
            self._finalize(ctx, routed, failed)
            raise
        ttft_ms = _ms(routed.started)
        decision = routed.decision
        check = self._adaptive.check_for(routed.escalation)
        if check is not None and self._adaptive.checks_streams_for(routed.escalation):
            held = [item async for item in items]
            draft = "".join(item for item in held if isinstance(item, str))
            verdict = await check.verdict(routed.plan, routed.requirements, draft)
            decision = replace(decision, check_verdict=str(verdict))
            items = replay(held)
            chain = self._adaptive.rerun(
                routed.ordered, decision, served, verdict, routed.escalation
            )
            if chain:
                items, more, served = await self._executor.stream(
                    chain, self._provider, open_stream
                )
                attempts = (*attempts, *more)
                decision = self._adaptive.rerun_decision(decision)
        await self._adaptive.after(ctx.tenant_id, attempts)
        return recorded(
            items,
            lambda usage, outcome: self._finalize(
                ctx,
                routed,
                _Served(decision, attempts, served, usage, outcome, ttft_ms),
            ),
            text_only=text_only,
        )

    @override
    async def stream(
        self, messages: list[LLMMessage], config: LLMConfig | None = None
    ) -> AsyncIterator[str]:
        """Route, then stream text from the planned chain.

        Args:
            messages: The conversation so far, oldest first.
            config: Per-call settings; ``None`` uses the provider's defaults.

        Returns:
            The stream of text deltas.

        """
        return cast(
            "AsyncIterator[str]",
            await self._stream(messages, config, text_only=True),
        )

    @override
    async def stream_with_usage(
        self, messages: list[LLMMessage], config: LLMConfig | None = None
    ) -> AsyncIterator[str | StreamUsage]:
        """Route, then stream with usage from the planned chain.

        Args:
            messages: The conversation so far, oldest first.
            config: Per-call settings; ``None`` uses the provider's defaults.

        Returns:
            The stream of text deltas, ending with the usage when the provider reports it.

        """
        return await self._stream(messages, config, text_only=False)

    @override
    def model_name(self) -> str:
        """Return the current step's default model.

        Policy and planning are not consulted.

        Returns:
            The current step's default model.

        """
        step = self._context().step
        route = self._routes.get(step) or self._routes.get(self._default_route)
        if route is None:
            return self.wrapped_provider.model_name()
        ref = next(r for r in self._catalog.refs if r.model_id == route.default_model)
        return self._provider(ref).model_name()

    @override
    async def __aenter__(self) -> Self:
        """Warm the classifiers (embed their exemplars); providers open lazily as built.

        A callee raises ``AppError``: ``UNAVAILABLE`` when a classifier's exemplars can't
        be embedded.

        Returns:
            This instance.

        """
        for classifier in self._classifiers:
            warm = getattr(classifier, "warm", None)
            if warm is not None:
                await warm()
        return self

    @override
    async def __aexit__(self, *exc: object) -> None:
        """Drain shadow plans, stop classifier background work, close the providers.

        The providers are the ones this gateway built.

        Args:
            *exc: The exception triple, if any.

        """
        if self._shadow is not None:
            await self._shadow.drain()
        for classifier in self._classifiers:
            aclose = getattr(classifier, "aclose", None)
            if aclose is not None:
                await aclose()
        for provider in self._providers.values():
            _ = await provider.__aexit__(None, None, None)
        self._providers.clear()


def _trace(decision: RouteDecision) -> None:
    """Record ``decision`` on a ``route.decision`` span (no query or answer text).

    Args:
        decision: The completed decision.

    """
    with _TRACER.start_as_current_span("route.decision") as span:
        span.set_attribute("route.name", decision.route)
        span.set_attribute("route.confidence", decision.confidence)
        span.set_attribute("route.model_id", decision.model_id)
        span.set_attribute("route.endpoint", decision.endpoint)
        span.set_attribute("route.decider", decision.decider)
        span.set_attribute("route.reason", decision.reason)
        span.set_attribute("route.attempts", len(decision.attempts))
        span.set_attribute("route.candidates", list(decision.candidates))
        span.set_attribute("route.outcome", decision.outcome)
        span.set_attribute("route.tokens_in", decision.tokens_in)
        span.set_attribute("route.tokens_out", decision.tokens_out)
        span.set_attribute("route.latency_ms", decision.latency_ms)
        if decision.ttft_ms is not None:
            span.set_attribute("route.ttft_ms", decision.ttft_ms)
        if decision.actual_cost is not None:
            span.set_attribute("route.actual_cost", float(decision.actual_cost))
        span.set_attribute("route.served_rank", decision.served_rank)
        span.set_attribute("route.selection_propensity", decision.selection_propensity)
        span.set_attribute("route.ranker_version", decision.ranker_version)
        span.set_attribute("route.classifier_version", decision.classifier_version)
        span.set_attribute("route.shadow_task_class", decision.shadow_task_class)
        span.set_attribute(
            "route.shadow_classifier_version", decision.shadow_classifier_version
        )


_INTERFACE_CHECK: type[ModelGateway] = RoutedGateway
"""Type-checker assertion that ``RoutedGateway`` satisfies ``ModelGateway``."""
