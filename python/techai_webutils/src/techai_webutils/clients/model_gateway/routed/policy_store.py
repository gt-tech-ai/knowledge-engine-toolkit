"""The ``config`` routing policy store: tenant and workspace policies from configuration.

A lookup is keyed only by the request's own tenant and workspace, so one tenant's pins or
allow-list can never resolve into another's route. A workspace policy replaces its
tenant's; a tenant with no policy gets the default ``RoutingPolicy()`` (people decide, no
pins). Each configured field is recorded in the policy's ``sources`` as set at ``tenant``
or ``workspace``, so a refusal can name where its rule was set.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

from techai_webutils.clients.model_gateway.routed.catalog import (
    as_mapping,
    as_strings,
    invalid,
)
from techai_webutils.core.types.routing import RoutingPolicy

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from techai_webutils.core.interfaces.routing import RoutingPolicyStore

_POLICY_FIELDS = frozenset(f.name for f in fields(RoutingPolicy)) - {"sources"}
"""The keys a policy mapping may carry (``sources`` is the store's, never configured)."""
SOURCE_TENANT = "tenant"
"""The scope node a tenant's configured policy is set at."""
SOURCE_WORKSPACE = "workspace"
"""The scope node a workspace's configured policy is set at."""
_DEFAULT = RoutingPolicy()
"""The policy of a tenant with none configured."""


class RoutingPolicyStoreKind(StrEnum):
    """The routing policy store backends."""

    CONFIG = "config"
    """Policies from configuration (ESO-projected in staging)."""


def _rules(raw: object, what: str) -> Mapping[str, tuple[str, ...]]:
    """Return a step → ids mapping with tuple values.

    Args:
        raw: The rules block.
        what: What it is, for the error.

    Returns:
        A step → ids mapping with tuple values.

    """
    return MappingProxyType({
        step: as_strings(ids, f"{what} {step}")
        for step, ids in as_mapping(raw, what).items()
    })


def routing_policy_from_mapping(
    raw: Mapping[str, object], *, source: str = ""
) -> RoutingPolicy:
    """Return the ``RoutingPolicy`` a configuration mapping describes.

    Args:
        raw: The policy's config block.
        source: The scope node the block is set at; each field it sets is recorded
            under it in ``sources`` (empty records none).

    Returns:
        The ``RoutingPolicy`` a configuration mapping describes.

    A callee raises ``AppError``: ``INVALID_INPUT`` for an unknown field or a malformed
    value.

    Raises:
        invalid: Routing policy has unknown fields ``sorted(unknown)``; routing policy
            max_cost_per_request must be a decimal.

    A ``version`` (the policy's compare-and-swap counter, folded into sticky-plan keys)
    is coerced to an ``int``. The escalation overrides (``escalate``,
    ``confidence_threshold``, ``max_escalations``, ``check``, ``stream_policy``) are
    checked against the values the gateway accepts; absent, each keeps the gateway's.

    """
    unknown = set(raw) - _POLICY_FIELDS
    if unknown:
        msg = f"routing policy has unknown fields {sorted(unknown)}"
        raise invalid(msg)
    values: dict[str, object] = dict(raw)
    for name in ("allow", "deny"):
        if name in values:
            values[name] = _rules(values[name], f"routing policy {name}")
    if "pins" in values:
        values["pins"] = MappingProxyType({
            str(k): str(v)
            for k, v in as_mapping(values["pins"], "routing policy pins").items()
        })
    if "version" in values:
        values["version"] = _version(values["version"])
    _check_escalation(values)
    if values.get("max_cost_per_request") is not None:
        try:
            values["max_cost_per_request"] = Decimal(str(values["max_cost_per_request"]))
        except InvalidOperation:
            msg = "routing policy max_cost_per_request must be a decimal"
            raise invalid(msg) from None
    if source:
        values["sources"] = MappingProxyType(dict.fromkeys(raw, source))
    return cast("Callable[..., RoutingPolicy]", RoutingPolicy)(**values)


_CHECKS = frozenset({"none", "overlord"})
"""The ``check`` values a policy may set."""
_STREAM_POLICIES = frozenset({"passthrough", "buffered"})
"""The ``stream_policy`` values a policy may set."""


def _is_fraction(value: object) -> bool:
    """Return whether ``value`` is a number in [0, 1] (a boolean is not).

    Args:
        value: The field's value.

    Returns:
        Whether ``value`` is a number in [0, 1].

    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return 0.0 <= float(value) <= 1.0


def _is_count(value: object) -> bool:
    """Return whether ``value`` is a non-negative integer (a boolean is not).

    Args:
        value: The field's value.

    Returns:
        Whether ``value`` is a non-negative integer.

    """
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


_ESCALATION_RULES: tuple[tuple[str, Callable[[object], bool], str], ...] = (
    ("escalate", lambda value: isinstance(value, bool), "a boolean"),
    ("confidence_threshold", _is_fraction, "a number in [0, 1]"),
    ("max_escalations", _is_count, "a non-negative integer"),
    ("check", lambda value: value in _CHECKS, "none or overlord"),
    ("stream_policy", lambda value: value in _STREAM_POLICIES, "passthrough or buffered"),
)
"""Each escalation override: its field, its check and what it must be."""


def _check_escalation(values: Mapping[str, object]) -> None:
    """Refuse a policy's escalation override that the gateway could not apply.

    Args:
        values: The policy's fields.

    Raises:
        invalid: ``escalate`` is not a boolean, ``confidence_threshold`` is not a
            number in [0, 1], ``max_escalations`` is not a non-negative integer, or
            ``check`` / ``stream_policy`` is not one of its values.

    """
    for name, valid, what in _ESCALATION_RULES:
        value = values.get(name)
        if value is not None and not valid(value):
            msg = f"routing policy {name} must be {what}"
            raise invalid(msg)


@dataclass(frozen=True, slots=True)
class ConfigPolicyStore:
    """Policies held in memory, loaded from configuration at boot."""

    policies: Mapping[str, RoutingPolicy]
    """Tenant id → its policy."""
    workspace_overrides: Mapping[tuple[str, str], RoutingPolicy]
    """(tenant id, workspace id) → a policy replacing the tenant's."""

    def policy(self, tenant_id: str, workspace_id: str) -> RoutingPolicy:
        """Return the workspace's policy, else the tenant's, else the default.

        Args:
            tenant_id: The tenant.
            workspace_id: The workspace within the tenant.

        Returns:
            The workspace's policy, else the tenant's, else the default.

        """
        override = self.workspace_overrides.get((tenant_id, workspace_id))
        if override is not None:
            return override
        return self.policies.get(tenant_id, _DEFAULT)


def routing_policy_store_from_config(raw: Mapping[str, object]) -> RoutingPolicyStore:
    """Build the policy store ``raw["kind"]`` selects (``config`` by default).

    ``raw`` carries ``policies`` (tenant → policy) and ``workspaces``
    (``tenant/workspace`` → policy).

    Args:
        raw: The store's config block.

    Returns:
        The policy store ``raw["kind"]`` selects (``config`` by default).

    A callee raises ``AppError``: ``INVALID_INPUT`` for an unknown kind or a malformed
    policy.

    Raises:
        invalid: Unknown routing policy store kind: ``kind``; workspace policy key ``key``
            must be tenant/workspace.

    """
    kind = str(raw.get("kind", RoutingPolicyStoreKind.CONFIG))
    if kind != RoutingPolicyStoreKind.CONFIG:
        msg = f"unknown routing policy store kind: {kind!r}"
        raise invalid(msg)
    policies = {
        tenant: routing_policy_from_mapping(
            as_mapping(spec, f"policy {tenant}"), source=SOURCE_TENANT
        )
        for tenant, spec in as_mapping(raw.get("policies", {}), "policies").items()
    }
    overrides: dict[tuple[str, str], RoutingPolicy] = {}
    for key, spec in as_mapping(raw.get("workspaces", {}), "workspaces").items():
        tenant, sep, workspace = key.partition("/")
        if not sep or not tenant or not workspace:
            msg = f"workspace policy key {key!r} must be tenant/workspace"
            raise invalid(msg)
        overrides[tenant, workspace] = routing_policy_from_mapping(
            as_mapping(spec, f"policy {key}"), source=SOURCE_WORKSPACE
        )
    return ConfigPolicyStore(
        policies=MappingProxyType(policies),
        workspace_overrides=MappingProxyType(overrides),
    )


def _version(raw: object) -> int:
    """Return a policy version as an ``int``.

    Args:
        raw: The configured or stored version (an ``int`` or its decimal string).

    Returns:
        The version.

    Raises:
        invalid: Routing policy version must be an integer.

    """
    try:
        return int(str(raw))
    except ValueError:
        msg = "routing policy version must be an integer"
        raise invalid(msg) from None
