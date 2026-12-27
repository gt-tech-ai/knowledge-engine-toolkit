"""The ``routed`` gateway kind's configuration.

A leaf module: the family's ``builder`` nests ``RoutedConfig`` in ``GatewayConfig``
and the routed gateway builds itself from it, so the config lives where neither
imports the other.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field


def _empty() -> Mapping[str, object]:
    """Return an empty mapping (a stage or store config left at its defaults).

    A plain ``dict``, not a ``MappingProxyType``: configs travel to Ray workers by pickle,
    and a mapping proxy cannot be pickled. The ``Mapping`` annotation keeps it read-only
    to callers.

    Returns:
        An empty mapping (a stage or store config left at its defaults).

    """
    return {}


@dataclass(frozen=True, slots=True)
class Tier:
    """A capability tier: the catalog (or priced) ids that serve it, best first."""

    models: tuple[str, ...]
    """The ids in preference order; a route on the tier plans onto them."""
    priced_only: bool = False
    """Whether the tier names models the gateway prices but never routes to (an embedder);
    no route may name it, and its ids need a price, not a catalog entry."""


DEFAULT_EXPECTED_OUTPUT_TOKENS = 512
"""The completion a cost estimate prices when the deployment configures none: a typical
answer's length, so a per-request cost cap is checked against a realistic call rather than
the ``max_tokens`` worst case."""


@dataclass(frozen=True, slots=True)
class RoutedConfig:
    """The ``routed`` kind's configuration: catalog.

    Routes and each stage's raw config.
    """

    catalog: Mapping[str, object] = field(default_factory=_empty)
    """Model id → capabilities, priors and endpoints (validated at boot)."""
    routes: Mapping[str, object] = field(default_factory=_empty)
    """Route name → tier or default model, preferred models and classifier exemplars."""
    tiers: Mapping[str, object] = field(default_factory=_empty)
    """Tier name → ``{models: [ids…], priced_only: bool}`` (validated at boot); a route
    names a tier instead of a ``default_model``."""
    default_route: str = ""
    """The route a step with no route of its own uses; empty makes that an error."""
    planner: Mapping[str, object] = field(default_factory=_empty)
    """The planner's config (``kind``: ``local``)."""
    classifier: Mapping[str, object] = field(default_factory=_empty)
    """The classifier's config (``kind``: ``stub``)."""
    ranker: Mapping[str, object] = field(default_factory=_empty)
    """The ranker's config (``kind``: ``static_order``)."""
    policy_store: Mapping[str, object] = field(default_factory=_empty)
    """The policy store's config (``kind``: ``config``; ``policies``, ``workspaces``)."""
    default_slo: str = "quality"
    """The ranking objective when neither the request nor the tenant policy names one."""
    max_attempts: int = 2
    """Most endpoints one call tries (open-breaker skips don't count)."""
    breaker_failures: int = 5
    """Consecutive transient failures that open an endpoint's breaker."""
    breaker_recovery_s: float = 30.0
    """Seconds an open breaker waits before letting a trial call through."""
    sink: Mapping[str, object] = field(default_factory=_empty)
    """The route-decision sink's config (``kind``: ``noop`` or ``analytics``)."""
    shadow: Mapping[str, object] | None = None
    """An alternative ``classifier`` / ``ranker`` / ``planner`` planned alongside the live
    one and never served; ``None`` (the default) runs no shadow."""
    escalation: Mapping[str, object] = field(default_factory=_empty)
    """When a call moves to a stronger model (``EscalationSettings``; off when empty)."""
    plan_cache: Mapping[str, object] = field(default_factory=_empty)
    """Where sticky plans are kept (``PlanCacheSettings``; ``noop`` when empty)."""
    expected_output_tokens: int = DEFAULT_EXPECTED_OUTPUT_TOKENS
    """The completion tokens a call's cost estimate (and a policy's cost cap) prices,
    at most the call's ``max_tokens``; 0 prices ``max_tokens``, the worst case."""
