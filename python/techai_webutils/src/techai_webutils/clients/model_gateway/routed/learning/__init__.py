"""The router's learning ports.

Where trained heads come from, where labels go, and where the ranker's priors come from.
"""

from techai_webutils.clients.model_gateway.routed.learning.builder import (
    PriorSourceKind,
    RouterArtifactSourceKind,
    RoutingSampleSinkKind,
    prior_source_from_config,
    router_artifact_registry_from_config,
    router_artifact_source_from_config,
    routing_sample_sink_from_config,
    routing_sample_source_from_config,
)

__all__ = [
    "PriorSourceKind",
    "RouterArtifactSourceKind",
    "RoutingSampleSinkKind",
    "prior_source_from_config",
    "router_artifact_registry_from_config",
    "router_artifact_source_from_config",
    "routing_sample_sink_from_config",
    "routing_sample_source_from_config",
]
