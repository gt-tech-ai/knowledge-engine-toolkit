"""The routed gateway's stage contracts: classify, rank, plan, store, cache and check.

The policy store holds tenant policy, the plan cache keeps a conversation's plan between
turns, and the checker judges a draft before it is sent. Each stage is a small protocol
with a ``Kind`` factory in the client tier, so a smarter stage (a semantic classifier, a
cost-aware ranker, a remote planner) is a config change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from techai_webutils.core.interfaces.model_gateway import RouteContext, RouteDecision
    from techai_webutils.core.types.route_classifier import (
        QueryEmbedding,
        RouterArtifact,
        RoutingSample,
    )
    from techai_webutils.core.types.routing import (
        CatalogEndpointRef,
        CheckVerdict,
        Classification,
        Plan,
        PlanInput,
        PlanRequest,
        RankerPriors,
        RankResult,
        Route,
        RouteRequirements,
        RoutingPlan,
        RoutingPolicy,
        StickyPlan,
    )


class RouteClassifier(Protocol):
    """Chooses the route (task class) for a request."""

    async def classify(
        self,
        ctx: RouteContext,
        query: str,
        *,
        embedding: QueryEmbedding | None = None,
    ) -> Classification:
        """Return the route and the confidence in it; never raise for a classifier outage.

        Args:
            ctx: The request's routing context.
            query: The text being routed.
            embedding: The query's embedding when the caller already computed it; a
                classifier that does not read embeddings ignores it.

        Returns:
            The chosen route and the classifier's confidence in it.

        """
        ...


class CandidateRanker(Protocol):
    """Orders the filtered candidates for a route."""

    async def rank(
        self,
        ctx: RouteContext,
        route: Route,
        candidates: Sequence[CatalogEndpointRef],
        route_input: PlanInput,
    ) -> RankResult:
        """Return the candidates best first, with any the ranker dropped.

        ``route_input`` carries the request's requirements and the tenant policy
        (objective, hard caps, quality-floor rules).

        Args:
            ctx: The request's routing context.
            route: The route being planned.
            candidates: The endpoints the policy filter allowed.
            route_input: The request's size and requirements.

        Returns:
            The candidates best first, and the ones the ranker dropped.

        """
        ...


class RoutePlanner(Protocol):
    """Turns a request and its filtered candidates into an ordered plan."""

    async def plan(self, ctx: RouteContext, route_input: PlanInput) -> Plan:
        """Return the endpoints to try, in order.

        Args:
            ctx: The request's routing context.
            route_input: The request's size and requirements.

        Returns:
            The endpoints to try, in order.

        """
        ...


class RoutingPolicyStore(Protocol):
    """Supplies the routing policy for a tenant and workspace."""

    def policy(self, tenant_id: str, workspace_id: str) -> RoutingPolicy:
        """Return the workspace's policy, else the tenant's, else the default policy.

        Args:
            tenant_id: The tenant.
            workspace_id: The workspace within the tenant.

        Returns:
            The workspace's policy, else the tenant's, else the default.

        """
        ...


@runtime_checkable
class CommittedPolicyStore(RoutingPolicyStore, Protocol):
    """A policy store that also names the commit each stored policy was saved at.

    The routed gateway checks for it at runtime and, when its store is one, records the
    commit on the call's ``RouteDecision.policy_commit``.
    """

    def policy_with_commit(
        self, tenant_id: str, workspace_id: str
    ) -> tuple[RoutingPolicy, str]:
        """Return the policy ``policy`` returns, with the commit it was stored at.

        Args:
            tenant_id: The tenant.
            workspace_id: The workspace within the tenant.

        Returns:
            The policy, and its commit; ``""`` when the policy is the fallback's.

        """
        ...


class RouteDecisionSink(Protocol):
    """Receives each finalized ``RouteDecision`` (live and shadow) for analysis."""

    def record(self, decision: RouteDecision, ctx: RouteContext) -> None:
        """Hand ``decision`` off without blocking.

        The gateway counts a failure and never raises.

        Args:
            decision: How the gateway routed the call.
            ctx: The request's routing context.

        """
        ...


class RouteTransport(Protocol):
    """Carries a ``PlanRequest`` to a remote planner.

    The product's gRPC client implements it.
    """

    async def route(
        self,
        request: PlanRequest,
        *,
        timeout_s: float,
        metadata: Sequence[tuple[str, str]],
    ) -> RoutingPlan:
        """Return the remote plan.

        A failure raises a coded ``AppError`` (``UNAVAILABLE`` when transient).

        Args:
            request: The plan request sent to the remote planner.
            timeout_s: The call's deadline, in seconds.
            metadata: Call metadata (trace context, service token).

        Returns:
            The remote planner's plan.

        """
        ...


class CacheKey(Protocol):
    """A key in a ``RoutePlanCache``: its storage string and its invalidation scope.

    ``PlanCacheKey`` (a conversation's plan) and ``ConversationHintKey`` (the Overlord's
    class hint) both satisfy it, so one backend stores both.
    """

    @property
    def scope(self) -> str:
        """The scope an ``invalidate`` call drops the key with (its organization)."""
        ...

    def render(self) -> str:
        """Return the key's storage string.

        Returns:
            The key's storage string.

        """
        ...


class RoutePlanCache(Protocol):
    """Keeps a conversation's plan so its next turns skip planning.

    A backend failure is a miss, never an error: stickiness is an optimisation.
    """

    async def get(self, key: CacheKey) -> StickyPlan | None:
        """Return the plan stored under ``key``; ``None`` when there is none.

        Args:
            key: Where the plan is stored.

        Returns:
            The stored plan, or ``None`` (absent, expired, invalidated or unreadable).

        """
        ...

    async def put(self, key: CacheKey, plan: StickyPlan) -> None:
        """Store ``plan`` under ``key`` for the configured TTL.

        Args:
            key: Where the plan is stored.
            plan: The plan.

        """
        ...

    async def invalidate(self, scope: str) -> None:
        """Drop every plan stored under ``scope`` (an organization).

        Args:
            scope: The organization whose plans go.

        """
        ...


class RouteChecker(Protocol):
    """Judges a draft answer before it is sent (the routed gateway's post-check).

    The gateway bounds the call with a timeout and sends the draft unchecked when it
    times out or raises, so a checker never stops an answer.
    """

    async def check(
        self, plan: Plan, requirements: RouteRequirements, draft: str
    ) -> CheckVerdict:
        """Return whether ``draft`` is good enough to send.

        Args:
            plan: The plan the draft was served under.
            requirements: What the call needed.
            draft: The answer the served endpoint produced (never logged).

        Returns:
            The verdict; a rejection re-runs the call one step up when the bound allows.

        """
        ...


class RouterArtifactSource(Protocol):
    """Loads trained classifier heads from the router artifact registry by version."""

    async def load(self, version: str) -> RouterArtifact | None:
        """Return the artifact the registry holds under ``version``.

        A registry that cannot be read raises ``AppError(UNAVAILABLE)``; the caller keeps
        its last good artifact.

        Args:
            version: A registry version, or an alias the registry resolves (``live``,
                ``shadow``).

        Returns:
            The artifact, or ``None`` when the registry holds none under ``version``.

        """
        ...


class PriorSource(Protocol):
    """Loads the historical ranker's reward priors from where they are materialized."""

    async def load(self) -> RankerPriors:
        """Return the current snapshot of reward priors.

        A store that cannot be read raises ``AppError(UNAVAILABLE)``; the ranker keeps
        its last good snapshot.

        Returns:
            The priors (empty when nothing has been scored yet).

        """
        ...


class RoutingSampleSink(Protocol):
    """Publishes the teacher's labels as training samples for the next artifact."""

    async def publish(self, sample: RoutingSample) -> None:
        """Publish ``sample`` when its tenant opted in to training; drop it otherwise.

        Args:
            sample: The label (embedding, class, needs); never the query text.

        """
        ...


class RoutingSampleSource(Protocol):
    """Reads the training samples a ``RoutingSampleSink`` kept, for the next artifact."""

    async def read(
        self, *, since: date, until: date, sources: frozenset[str]
    ) -> list[RoutingSample]:
        """Return the samples published on the days ``since``..``until`` (inclusive).

        A store that cannot be read raises ``AppError(UNAVAILABLE)``: a training run on a
        silently empty set would publish a worse head.

        Args:
            since: The first UTC day.
            until: The last UTC day.
            sources: The sample sources to read (``SampleSource`` values).

        Returns:
            The samples, unreadable lines skipped.

        """
        ...


class RouterArtifactRegistry(Protocol):
    """Writes trained classifier heads to the router artifact registry.

    Versions are immutable; the only alias a writer moves is ``shadow``. Which version
    plans is configuration, never an alias the trainer can move.
    """

    async def publish(
        self, artifact: RouterArtifact, *, files: Mapping[str, bytes]
    ) -> str:
        """Write ``artifact`` and its side files as a new version.

        Args:
            artifact: The head; its ``version`` names the directory.
            files: Extra files kept beside it (the manifest, the evaluation report).

        Returns:
            The version written.

        """
        ...

    async def move_alias(self, alias: str, version: str) -> None:
        """Point ``alias`` at a published ``version``.

        Args:
            alias: ``shadow``.
            version: A published version.

        """
        ...
