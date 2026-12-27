"""``AdaptiveExecution``: the routed gateway's escalation, post-check and invalidation.

The gateway owns routing and execution; this collaborator owns what adapts a call to its
plan once the planner has answered (settings: ``EscalationSettings``):

- ``escalated`` applies the plan's own caps (``directives.within_plan_caps``), then
  pre-escalation (``escalation.pre_escalate``), counting
  ``routed_escalations_total{stage=pre,reason}``;
- ``check_for`` is the bounded, fail-open ``DraftCheck`` when ``enabled`` and a ``check``
  is configured, else ``None``; ``rerun`` and ``rerun_decision`` turn a rejection into one
  re-run one step up (``stage=post``, reason ``check_rejected``);
- ``after`` invalidates the org's sticky plans once a call saw a failed or breaker-open
  endpoint (``routed_plan_cache_total{result=invalidated}``).

A tenant's ``RoutingPolicy`` may override the settings per call (``settings_for``):
``escalate``, ``confidence_threshold``, ``max_escalations``, ``check`` (it runs
wherever the gateway configures a check or is given a checker; with neither, a tenant's
``overlord`` changes nothing) and
``stream_policy``. ``escalated``, ``check_for``, ``checks_streams_for`` and ``rerun``
take the merged settings.

``adaptive_settings`` validates a ``RoutedConfig``'s ``escalation`` and ``plan_cache``
blocks at boot.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, final

from pydantic import ValidationError

from techai_webutils.clients.model_gateway.routed.check import (
    DraftCheck,
    NoopRouteChecker,
    Verdict,
)
from techai_webutils.clients.model_gateway.routed.directives import (
    OVER_CAP,
    within_plan_caps,
)
from techai_webutils.clients.model_gateway.routed.escalation import (
    pre_escalate,
    rerun_chain,
)
from techai_webutils.clients.model_gateway.routed.plan_cache.builder import (
    PLAN_CACHE_METRIC,
)
from techai_webutils.clients.model_gateway.routed.settings import (
    EscalationSettings,
    PlanCacheSettings,
)
from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from decimal import Decimal

    from techai_webutils.clients.model_gateway.routed.config import RoutedConfig
    from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
    from techai_webutils.core.interfaces.model_gateway import RouteAttempt, RouteDecision
    from techai_webutils.core.interfaces.routing import RouteChecker, RoutePlanCache
    from techai_webutils.core.types.routing import (
        CatalogEndpointRef,
        Plan,
        RoutingPolicy,
    )

CHECK_REJECTED = "check_rejected"
"""The escalation reason of a call re-run after its draft was rejected."""

ESCALATED = "escalated"
"""The plan reason ``escalated`` sets on a plan it moved one step up."""


def adaptive_settings(
    config: RoutedConfig,
) -> tuple[EscalationSettings, PlanCacheSettings]:
    """Validate ``config``'s escalation and plan-cache blocks.

    Args:
        config: The routed gateway's config.

    Returns:
        The typed escalation and plan-cache settings.

    Raises:
        AppError: ``INVALID_INPUT`` naming the first invalid field.

    """
    try:
        return (
            EscalationSettings.model_validate(dict(config.escalation)),
            PlanCacheSettings.model_validate(dict(config.plan_cache)),
        )
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        msg = f"routed escalation or plan_cache is invalid at {where}: {first['msg']}"
        raise AppError(ErrorCode.INVALID_INPUT, msg) from exc


@final
class AdaptiveExecution:
    """Escalates, checks and invalidates for one routed gateway."""

    def __init__(
        self,
        settings: EscalationSettings,
        *,
        checker: RouteChecker | None = None,
        plan_cache: RoutePlanCache | None = None,
        metrics: MetricsProvider | None = None,
    ) -> None:
        """Bind the settings, the checker, the plan cache and the counters.

        Args:
            settings: When to escalate and whether to check.
            checker: Judges drafts when a check is on (noop when ``None``). A checker
                given here is armed even while the deployment's own check is off, so
                a tenant policy that turns the check on (``settings_for``) is honoured.
            plan_cache: Invalidated after a failed endpoint; ``None`` keeps none.
            metrics: Emits the escalation, check and plan-cache series.

        """
        self.settings = settings
        self._plan_cache = plan_cache
        self._draft_check: DraftCheck | None = None
        if settings.check != "none" or checker is not None:
            self._draft_check = DraftCheck(
                checker or NoopRouteChecker(),
                timeout_ms=settings.check_timeout_ms,
                metrics=metrics,
            )
        self._cache_results: MetricCounter | None = None
        self._escalations: MetricCounter | None = None
        if metrics is not None:
            self._cache_results = metrics.counter(
                PLAN_CACHE_METRIC, "Sticky-plan cache results.", ["result"]
            )
            self._escalations = metrics.counter(
                "routed_escalations_total",
                "Routed escalations by stage (pre, post) and reason.",
                ["stage", "reason"],
            )

    def settings_for(self, policy: RoutingPolicy) -> EscalationSettings:
        """Return the configured settings with ``policy``'s overrides applied.

        Args:
            policy: The call's routing policy.

        Returns:
            The settings one call of ``policy``'s tenant runs under; the configured
            ones when the policy overrides nothing.

        """
        overrides = {
            "enabled": policy.escalate,
            "confidence_threshold": policy.confidence_threshold,
            "max_escalations": policy.max_escalations,
            "check": policy.check,
            "stream_policy": policy.stream_policy,
        }
        update = {k: v for k, v in overrides.items() if v is not None}
        if not update:
            return self.settings
        return self.settings.model_copy(update=update)

    def check_for(self, settings: EscalationSettings) -> DraftCheck | None:
        """Return the draft check a call under ``settings`` runs, if any.

        Args:
            settings: The call's settings (``settings_for``).

        Returns:
            The armed check when ``settings`` enables escalation and keeps a check;
            ``None`` otherwise, or when the gateway has neither a configured check nor a
            checker.

        """
        if not settings.enabled or settings.check == "none":
            return None
        return self._draft_check

    def checks_streams_for(self, settings: EscalationSettings) -> bool:
        """Return whether a stream under ``settings`` is buffered and checked.

        Args:
            settings: The call's settings (``settings_for``).

        Returns:
            Whether a check runs and ``stream_policy`` is ``buffered``.

        """
        checked = self.check_for(settings) is not None
        return checked and settings.stream_policy == "buffered"

    def escalated(
        self,
        plan: Plan,
        cost_of: Callable[[str], Decimal | None],
        catalog: Sequence[CatalogEndpointRef],
        settings: EscalationSettings | None = None,
    ) -> Plan:
        """Apply ``plan``'s own caps, then pre-escalation.

        Args:
            plan: The planner's plan.
            cost_of: An endpoint key's estimated call cost.
            catalog: Every catalog endpoint (to name what a cap removed).
            settings: The call's settings (``settings_for``); ``None`` uses the
                configured ones.

        Returns:
            The plan over the endpoints within its caps, moved one step up (reason
            ``escalated``) when it asks for it or is unsure; ``escalation_reason`` says
            why, or why it could not.

        """
        kept, capped = within_plan_caps(plan, cost_of)
        plan = replace(plan, ordered=kept, rejections={**plan.rejections, **capped})
        blocked = tuple(r for r in catalog if plan.rejections.get(r.key) == OVER_CAP)
        step = pre_escalate(plan, settings or self.settings, blocked=blocked)
        if step.reason:
            self._count("pre", step.reason)
        if not step.escalated:
            return replace(plan, escalation_reason=step.reason)
        return replace(
            plan, ordered=step.ordered, reason=ESCALATED, escalation_reason=step.reason
        )

    def rerun(
        self,
        ordered: tuple[CatalogEndpointRef, ...],
        decision: RouteDecision,
        served: CatalogEndpointRef,
        verdict: Verdict,
        settings: EscalationSettings | None = None,
    ) -> tuple[CatalogEndpointRef, ...]:
        """Return where a rejected draft is re-run; empty when it is sent as is.

        Args:
            ordered: The endpoints the call tried.
            decision: Its decision so far.
            served: The endpoint whose draft was checked.
            verdict: The check's verdict.
            settings: The call's settings (``settings_for``); ``None`` uses the
                configured ones.

        Returns:
            The re-run chain (empty unless rejected and the escalation bound allows).

        """
        if verdict != Verdict.REJECTED:
            return ()
        steps = 1 if decision.escalated else 0
        return rerun_chain(ordered, served, settings or self.settings, steps_taken=steps)

    def rerun_decision(self, decision: RouteDecision) -> RouteDecision:
        """Mark ``decision`` as re-run after a rejected check, and count it.

        Args:
            decision: The decision so far.

        Returns:
            The decision, escalated for ``check_rejected``.

        """
        self._count("post", CHECK_REJECTED)
        return replace(decision, escalated=True, escalation_reason=CHECK_REJECTED)

    async def after(self, tenant_id: str, attempts: tuple[RouteAttempt, ...]) -> None:
        """Invalidate the org's sticky plans once an endpoint failed or was breaker-open.

        Args:
            tenant_id: The call's organization.
            attempts: What the executor tried.

        """
        if self._plan_cache is None or all(a.outcome == "ok" for a in attempts):
            return
        await self._plan_cache.invalidate(tenant_id)
        if self._cache_results is not None:
            self._cache_results.inc(result="invalidated")

    def _count(self, stage: str, reason: str) -> None:
        """Count one escalation (or a blocked one) at ``stage``.

        Args:
            stage: ``pre`` or ``post``.
            reason: Why.

        """
        if self._escalations is not None:
            self._escalations.inc(stage=stage, reason=reason)
