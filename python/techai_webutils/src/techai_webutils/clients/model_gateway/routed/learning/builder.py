"""Config-selected factories for the router's learning ports.

``RouterArtifactSource`` loads trained classifier heads; ``RoutingSampleSink`` keeps the
teacher's labels; ``PriorSource`` loads the historical ranker's reward priors. Only the
defaults ship here (``none`` and ``noop``); the registry and
training-store backends arrive with the training loop and register as new kinds.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from techai_webutils.clients.model_gateway.routed.learning.noop import (
    NoopRoutingSampleSink,
    NoPriorSource,
    NoRouterArtifactSource,
)
from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Mapping

    from techai_webutils.core.interfaces.routing import (
        PriorSource,
        RouterArtifactSource,
        RoutingSampleSink,
    )


class RouterArtifactSourceKind(StrEnum):
    """The router artifact registry backends."""

    NONE = "none"
    """No registry: no artifact is ever live (the default)."""


class RoutingSampleSinkKind(StrEnum):
    """The training-sample sink backends."""

    NOOP = "noop"
    """Drops every sample (the default)."""


def router_artifact_source_from_config(
    raw: Mapping[str, object],
) -> RouterArtifactSource:
    """Build the artifact source ``raw["kind"]`` selects (``none`` by default).

    Args:
        raw: The source's config block.

    Returns:
        The artifact source.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind.

    """
    kind = str(raw.get("kind", RouterArtifactSourceKind.NONE))
    if kind == RouterArtifactSourceKind.NONE:
        return NoRouterArtifactSource()
    msg = f"unknown router artifact source kind: {kind!r}"
    raise AppError(ErrorCode.INVALID_INPUT, msg)


def routing_sample_sink_from_config(raw: Mapping[str, object]) -> RoutingSampleSink:
    """Build the sample sink ``raw["kind"]`` selects (``noop`` by default).

    Args:
        raw: The sink's config block.

    Returns:
        The sample sink.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind.

    """
    kind = str(raw.get("kind", RoutingSampleSinkKind.NOOP))
    if kind == RoutingSampleSinkKind.NOOP:
        return NoopRoutingSampleSink()
    msg = f"unknown routing sample sink kind: {kind!r}"
    raise AppError(ErrorCode.INVALID_INPUT, msg)


class PriorSourceKind(StrEnum):
    """The ranker prior store backends."""

    NONE = "none"
    """No priors: the historical ranker ranks in its fallback's order (the default)."""


def prior_source_from_config(raw: Mapping[str, object]) -> PriorSource:
    """Build the prior source ``raw["kind"]`` selects (``none`` by default).

    Args:
        raw: The source's config block.

    Returns:
        The prior source.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind.

    """
    kind = str(raw.get("kind", PriorSourceKind.NONE))
    if kind == PriorSourceKind.NONE:
        return NoPriorSource()
    msg = f"unknown ranker prior source kind: {kind!r}"
    raise AppError(ErrorCode.INVALID_INPUT, msg)
