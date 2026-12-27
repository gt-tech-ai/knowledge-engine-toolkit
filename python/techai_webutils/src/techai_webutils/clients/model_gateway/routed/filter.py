"""Stage 1 of a routed call: the deterministic filter.

Every endpoint is checked, in order, for capability (window, streaming and the hard
needs: tools, JSON, vision), data
policy (region, zero retention, off-cloud), the step's deny list and the step's allow
list; each drop records a reason (``capability``, ``data_policy``, ``denied``,
``not_allowed``). An explicit choice — the end user's (``user`` mode, or ``overlord`` with
``user_override``) or else a pin — narrows the candidates to that model *before* the
rules, so neither can bypass them. An empty result is never a silent default:
``RoutingRefusedError`` (``FORBIDDEN``) when a policy rule removed a candidate, else
``INVALID_INPUT`` (no model fits the request). The refusal names the rule that removed
the last candidate, applying the rules as successive stages to the models that fit (the
allow list, then the deny list, then the data policy, so the lists' own choices are
weighed against the data policy last): the first stage that leaves none is the one
named, with the scope node that set it (``RoutingPolicy.sources``). A pin that
the catalog lacks, or that the rules remove, is ``stranded_pin``.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from techai_webutils.core.errors import AppError, ErrorCode, RoutingRefusedError
from techai_webutils.core.types.routing import PlanRequirements, RefusalRule

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from techai_webutils.core.interfaces.model_gateway import RouteContext
    from techai_webutils.core.types.routing import (
        Capabilities,
        CatalogEndpointRef,
        RouteRequirements,
        RoutingPolicy,
    )

_POLICY_REASONS = frozenset({"data_policy", "denied", "not_allowed"})
"""Rejection reasons that make an empty result a policy denial (``FORBIDDEN``)."""


@dataclass(frozen=True, slots=True)
class FilterResult:
    """What survived the filter, and why the rest did not."""

    kept: tuple[CatalogEndpointRef, ...]
    """Surviving endpoints, in catalog order."""
    rejections: Mapping[str, str]
    """Endpoint key → why it was dropped."""
    direct_model: str | None
    """The model an explicit choice selected (the plan stage is skipped), if any."""
    decider: str
    """``user`` or ``admin_pin`` for a direct choice, else ``local``."""


def _fits(ref: CatalogEndpointRef, req: RouteRequirements) -> bool:
    """Return whether ``ref``'s model can technically serve ``req``.

    Args:
        ref: The endpoint.
        req: What the call needs.

    Returns:
        Whether ``ref``'s model can technically serve ``req``.

    """
    caps = ref.capabilities
    return (
        caps.context_tokens >= req.prompt_tokens + req.max_tokens
        and (caps.streaming or not req.streaming)
        and _meets(
            caps, PlanRequirements(tools=req.tools, json=req.json, vision=req.vision)
        )
    )


def _meets(caps: Capabilities, needs: PlanRequirements) -> bool:
    """Return whether ``caps`` cover the hard needs (tools, JSON, vision) in ``needs``.

    Long context is a window check (``_fits``) and reasoning only sets the plan's level,
    so neither is a hard need here.

    Args:
        caps: A model's capabilities.
        needs: What the task needs.

    Returns:
        Whether every hard need is met.

    """
    return (
        (caps.tools or not needs.tools)
        and (caps.json or not needs.json)
        and (caps.vision or not needs.vision)
    )


def drop_unmet_needs(
    candidates: tuple[CatalogEndpointRef, ...], needs: PlanRequirements
) -> tuple[tuple[CatalogEndpointRef, ...], Mapping[str, str]]:
    """Drop the candidates that cannot meet a classifier-predicted hard need.

    A prediction is a guess: when it would drop every candidate, nothing is dropped and
    the request is served as the filter left it.

    Args:
        candidates: The filtered endpoints.
        needs: The needs the classifier predicted.

    Returns:
        The kept endpoints (catalog order) and endpoint key → ``capability`` for each
        dropped one.

    """
    kept = tuple(ref for ref in candidates if _meets(ref.capabilities, needs))
    if not kept:
        return candidates, MappingProxyType({})
    dropped = {ref.key: "capability" for ref in candidates if ref not in kept}
    return kept, MappingProxyType(dropped)


def _data_policy_ok(ref: CatalogEndpointRef, policy: RoutingPolicy) -> bool:
    """Return whether ``ref`` satisfies residency, retention and the off-cloud rule.

    Args:
        ref: The endpoint.
        policy: The tenant's routing policy.

    Returns:
        Whether ``ref`` satisfies residency, retention and the off-cloud rule.

    """
    return (
        (not policy.region or ref.region == policy.region)
        and (ref.zero_retention or not policy.zero_retention)
        and (policy.allow_off_cloud or not ref.leaves_cloud_boundary)
    )


_DATA_POLICY_FIELDS: Final[
    tuple[tuple[str, Callable[[CatalogEndpointRef, RoutingPolicy], bool]], ...]
] = (
    ("region", lambda ref, policy: not policy.region or ref.region == policy.region),
    (
        "zero_retention",
        lambda ref, policy: ref.zero_retention or not policy.zero_retention,
    ),
    (
        "allow_off_cloud",
        lambda ref, policy: policy.allow_off_cloud or not ref.leaves_cloud_boundary,
    ),
)
"""Each data-policy field and whether an endpoint satisfies it, in the order a refusal
names the field that set the rule."""


def _data_policy_scope(
    refs: tuple[CatalogEndpointRef, ...], policy: RoutingPolicy
) -> str:
    """Return the scope node of the first data-policy field that rejects any of ``refs``.

    Args:
        refs: The endpoints the data policy removed.
        policy: The tenant's routing policy.

    Returns:
        That field's scope node; empty when unknown.

    """
    for name, satisfied in _DATA_POLICY_FIELDS:
        if any(not satisfied(ref, policy) for ref in refs):
            return policy.source_of(name)
    return ""


def _refusing_rule(
    pool: tuple[CatalogEndpointRef, ...],
    policy: RoutingPolicy,
    step: str,
    req: RouteRequirements,
) -> tuple[RefusalRule, str]:
    """Return the policy stage that removed the last candidate, and its scope node.

    Args:
        pool: The endpoints the call could have used (narrowed to an explicit choice).
        policy: The tenant's routing policy.
        step: The pipeline step.
        req: What the call needs.

    Returns:
        The rule and the scope node that set it (empty when unknown).

    """
    left = tuple(ref for ref in pool if _fits(ref, req))
    allowed = policy.allowed(step)
    stages: tuple[
        tuple[
            RefusalRule,
            Callable[[CatalogEndpointRef], bool],
            Callable[[tuple[CatalogEndpointRef, ...]], str],
        ],
        ...,
    ] = (
        (
            RefusalRule.ALLOW_LIST,
            lambda ref: not allowed or ref.model_id in allowed,
            lambda _removed: policy.source_of("allow"),
        ),
        (
            RefusalRule.DENY_LIST,
            lambda ref: ref.model_id not in policy.denied(step),
            lambda _removed: policy.source_of("deny"),
        ),
        (
            RefusalRule.DATA_POLICY,
            lambda ref: _data_policy_ok(ref, policy),
            lambda removed: _data_policy_scope(removed, policy),
        ),
    )
    for rule, keeps, scope_of in stages:
        kept = tuple(ref for ref in left if keeps(ref))
        if not kept:
            return rule, scope_of(left)
        left = kept
    return RefusalRule.DATA_POLICY, ""


def _rejection(
    ref: CatalogEndpointRef, policy: RoutingPolicy, step: str, req: RouteRequirements
) -> str | None:
    """Return why ``ref`` may not serve this request, or ``None`` when it may.

    Args:
        ref: The endpoint.
        policy: The tenant's routing policy.
        step: The pipeline step.
        req: What the call needs.

    Returns:
        Why ``ref`` may not serve this request, or ``None`` when it may.

    """
    if not _fits(ref, req):
        return "capability"
    if not _data_policy_ok(ref, policy):
        return "data_policy"
    if ref.model_id in policy.denied(step):
        return "denied"
    allowed = policy.allowed(step)
    if allowed and ref.model_id not in allowed:
        return "not_allowed"
    return None


def _direct_choice(policy: RoutingPolicy, ctx: RouteContext) -> tuple[str | None, str]:
    """Return the explicitly chosen model and who chose it, or ``(None, "local")``.

    Args:
        policy: The tenant's routing policy.
        ctx: The call's route context.

    Returns:
        The explicitly chosen model and who chose it, or ``(None, "local")``.

    """
    honours_user = policy.mode == "user" or policy.user_override
    if ctx.model_preference and honours_user:
        return ctx.model_preference, "user"
    pinned = policy.pin(ctx.step)
    if pinned:
        return pinned, "admin_pin"
    return None, "local"


def filter_candidates(
    refs: tuple[CatalogEndpointRef, ...],
    policy: RoutingPolicy,
    ctx: RouteContext,
    req: RouteRequirements,
) -> FilterResult:
    """Return the endpoints that may serve ``ctx``'s request under ``policy``.

    Args:
        refs: Every catalog endpoint.
        policy: The tenant's routing policy.
        ctx: The call's route context.
        req: What the call needs.

    Returns:
        The endpoints that may serve ``ctx``'s request under ``policy``.

    Raises:
        RoutingRefusedError: ``FORBIDDEN`` when policy leaves nothing, naming the rule
            (``stranded_pin`` for a pin the catalog lacks or the rules remove).
        AppError: ``INVALID_INPUT`` when no model fits the request or the end user's
            choice names a model the catalog lacks.

    """
    direct, decider = _direct_choice(policy, ctx)
    pool = refs
    if direct is not None:
        pool = tuple(ref for ref in refs if ref.model_id == direct)
        if not pool and decider == "admin_pin":
            msg = f"pinned model {direct!r} is not in the catalog"
            raise RoutingRefusedError(
                msg,
                rule=RefusalRule.STRANDED_PIN,
                scope=policy.source_of("pins"),
            )
        if not pool:
            msg = f"model {direct!r} is not in the catalog"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
    rejections: dict[str, str] = {}
    kept: list[CatalogEndpointRef] = []
    for ref in pool:
        reason = _rejection(ref, policy, ctx.step, req)
        if reason is None:
            kept.append(ref)
        else:
            rejections[ref.key] = reason
    if not kept:
        if _POLICY_REASONS & set(rejections.values()):
            rule, scope = _refusing_rule(pool, policy, ctx.step, req)
            if decider == "admin_pin":
                msg = f"pinned model {direct!r} is removed by {rule}"
                raise RoutingRefusedError(
                    msg,
                    rule=RefusalRule.STRANDED_PIN,
                    scope=policy.source_of("pins"),
                    facts={"removed_by": str(rule)},
                )
            msg = f"routing policy allows no endpoint ({rule})"
            raise RoutingRefusedError(msg, rule=rule, scope=scope)
        raise AppError(ErrorCode.INVALID_INPUT, "no model fits the request")
    return FilterResult(
        kept=tuple(kept),
        rejections=MappingProxyType(rejections),
        direct_model=direct,
        decider=decider,
    )
