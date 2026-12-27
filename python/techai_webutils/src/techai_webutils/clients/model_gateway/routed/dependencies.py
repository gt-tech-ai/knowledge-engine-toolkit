"""What ``RoutedGateway`` takes: its parsed parts, or its config-time collaborators.

``RoutedGatewayDependencies`` is what the constructor binds; ``from_config`` builds it
from a ``RoutedConfig`` and a ``RoutedGatewayConfigDependencies``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from techai_webutils.clients.model_gateway.routed.config import (
    DEFAULT_EXPECTED_OUTPUT_TOKENS,
)
from techai_webutils.clients.model_gateway.routed.settings import EscalationSettings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from techai_webutils.clients.model_gateway.routed.catalog import ModelCatalog
    from techai_webutils.clients.model_gateway.routed.executor import ChainExecutor
    from techai_webutils.core.interfaces.cache import Cache
    from techai_webutils.core.interfaces.embedding import EmbeddingProvider
    from techai_webutils.core.interfaces.fact_publisher import FactPublisher
    from techai_webutils.core.interfaces.llm import LLMProvider
    from techai_webutils.core.interfaces.metrics import MetricsProvider
    from techai_webutils.core.interfaces.model_gateway import RouteContextProvider
    from techai_webutils.core.interfaces.routing import (
        RouteChecker,
        RouteClassifier,
        RouteDecisionSink,
        RoutePlanCache,
        RoutePlanner,
        RoutingPolicyStore,
    )
    from techai_webutils.core.interfaces.token_ledger import TokenLedger
    from techai_webutils.core.types.llm import LlmConfig
    from techai_webutils.core.types.routing import Route
    from techai_webutils.foundation.tokens.cost import PriceTable


@dataclass(frozen=True, kw_only=True)
class RoutedGatewayDependencies:
    """What ``RoutedGateway`` takes, grouped into one value."""

    catalog: ModelCatalog
    """The ``catalog`` value of ``RoutedGateway``."""

    routes: Mapping[str, Route]
    """The ``routes`` value of ``RoutedGateway``."""

    default_route: str
    """The ``default_route`` value of ``RoutedGateway``."""

    policy_store: RoutingPolicyStore
    """The ``policy_store`` value of ``RoutedGateway``."""

    planner: RoutePlanner
    """The ``planner`` value of ``RoutedGateway``."""

    provider_factory: Callable[[LlmConfig], LLMProvider]
    """The ``provider_factory`` value of ``RoutedGateway``."""

    context_provider: RouteContextProvider
    """The ``context_provider`` value of ``RoutedGateway``."""

    executor: ChainExecutor | None = None
    """The ``executor`` value of ``RoutedGateway``."""

    sink: RouteDecisionSink | None = None
    """The ``sink`` value of ``RoutedGateway``."""

    prices: PriceTable | None = None
    """The ``prices`` value of ``RoutedGateway``."""

    shadow_planner: RoutePlanner | None = None
    """The ``shadow_planner`` value of ``RoutedGateway``."""

    classifiers: Sequence[RouteClassifier] = ()
    """The ``classifiers`` value of ``RoutedGateway``."""

    metrics: MetricsProvider | None = None
    """The ``metrics`` value of ``RoutedGateway``."""

    escalation: EscalationSettings = field(default_factory=EscalationSettings)
    """When a call steps up to a stronger model, and whether its draft is checked."""

    checker: RouteChecker | None = None
    """Judges drafts when ``escalation.check`` is set (the noop checker when ``None``)."""

    plan_cache: RoutePlanCache | None = None
    """The sticky-plan cache invalidated on a failed endpoint; ``None`` keeps none."""

    expected_output_tokens: int = DEFAULT_EXPECTED_OUTPUT_TOKENS
    """The completion tokens a cost estimate prices, at most ``max_tokens``; 0 prices
    ``max_tokens`` (``RoutedConfig.expected_output_tokens``)."""


@dataclass(frozen=True, kw_only=True)
class RoutedGatewayConfigDependencies:
    """What ``RoutedGateway`` takes, grouped into one value."""

    provider_factory: Callable[[LlmConfig], LLMProvider]
    """The ``provider_factory`` value of ``RoutedGateway``."""

    context_provider: RouteContextProvider
    """The ``context_provider`` value of ``RoutedGateway``."""

    priced_ids: frozenset[str] | None
    """The ``priced_ids`` value of ``RoutedGateway``."""

    withheld_ids: frozenset[str] = frozenset()
    """The ``withheld_ids`` value of ``ModelGatewayDependencies``."""

    embedding: EmbeddingProvider | None = None
    """The ``embedding`` value of ``RoutedGateway``."""

    ledger: TokenLedger | None = None
    """The ``ledger`` value of ``RoutedGateway``."""

    prices: PriceTable | None = None
    """The ``prices`` value of ``RoutedGateway``."""

    facts: FactPublisher | None = None
    """The ``facts`` value of ``RoutedGateway``."""

    metrics: MetricsProvider | None = None
    """The ``metrics`` value of ``RoutedGateway``."""

    planner_deps: Mapping[str, object] | None = None
    """The ``planner_deps`` value of ``RoutedGateway``."""

    policy_store: RoutingPolicyStore | None = None
    """The ``policy_store`` value of ``RoutedGateway``."""

    cache: Cache | None = None
    """The KE cache the ``redis`` plan cache stores sticky plans in."""

    checker: RouteChecker | None = None
    """The post-checker ``escalation.check: overlord`` runs (product-side transport)."""
