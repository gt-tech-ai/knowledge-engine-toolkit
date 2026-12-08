"""The router's learning ports: where trained heads come from and where labels go."""

from techai_webutils.clients.model_gateway.routed.learning.builder import (
    RouterArtifactSourceKind,
    RoutingSampleSinkKind,
    router_artifact_source_from_config,
    routing_sample_sink_from_config,
)

__all__ = [
    "RouterArtifactSourceKind",
    "RoutingSampleSinkKind",
    "router_artifact_source_from_config",
    "routing_sample_sink_from_config",
]
