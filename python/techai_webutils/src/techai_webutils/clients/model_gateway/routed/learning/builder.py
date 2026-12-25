"""Config-selected factories for the router's learning ports.

``RouterArtifactSource`` loads trained classifier heads; ``RoutingSampleSink`` keeps the
training labels and ``RoutingSampleSource`` reads them back; ``PriorSource`` loads the
historical ranker's reward priors. The defaults (``none`` and ``noop``) need nothing; the
``object_store`` kinds take the injected ``StorageClient``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, cast

from techai_webutils.clients.model_gateway.routed.learning.noop import (
    NoopRoutingSampleSink,
    NoPriorSource,
    NoRouterArtifactSource,
    NoRoutingSampleSource,
)
from techai_webutils.clients.model_gateway.routed.learning.object_store import (
    SAMPLE_SINK_METRIC,
    ObjectStoreRoutingSampleSink,
    ObjectStoreRoutingSampleSource,
    SampleStoreSettings,
)
from techai_webutils.clients.model_gateway.routed.learning.registry import (
    ObjectStoreRouterArtifactRegistry,
    ObjectStoreRouterArtifactSource,
    RegistryLayout,
)
from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Mapping

    from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
    from techai_webutils.core.interfaces.routing import (
        PriorSource,
        RouterArtifactRegistry,
        RouterArtifactSource,
        RoutingSampleSink,
        RoutingSampleSource,
    )
    from techai_webutils.core.interfaces.storage import StorageClient


class RouterArtifactSourceKind(StrEnum):
    """The router artifact registry backends."""

    NONE = "none"
    """No registry: no artifact is ever live (the default)."""
    OBJECT_STORE = "object_store"
    """Versions and aliases in object storage (``<prefix>/artifacts/``)."""


class RoutingSampleSinkKind(StrEnum):
    """The training-sample sink backends."""

    NOOP = "noop"
    """Drops every sample (the default)."""
    OBJECT_STORE = "object_store"
    """JSON-lines batches in object storage, partitioned by day and source."""


def router_artifact_source_from_config(
    raw: Mapping[str, object], *, storage: StorageClient | None = None
) -> RouterArtifactSource:
    """Build the artifact source ``raw["kind"]`` selects (``none`` by default).

    Args:
        raw: The source's config block (``kind``; ``bucket`` and ``prefix`` for
            ``object_store``).
        storage: The store the ``object_store`` kind reads.

    Returns:
        The artifact source.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind, or ``object_store`` with no
            storage or no bucket.

    """
    kind = str(raw.get("kind", RouterArtifactSourceKind.NONE))
    if kind == RouterArtifactSourceKind.NONE:
        return NoRouterArtifactSource()
    if kind == RouterArtifactSourceKind.OBJECT_STORE:
        return ObjectStoreRouterArtifactSource(*_registry(raw, storage))
    msg = f"unknown router artifact source kind: {kind!r}"
    raise AppError(ErrorCode.INVALID_INPUT, msg)


def router_artifact_registry_from_config(
    raw: Mapping[str, object], *, storage: StorageClient | None = None
) -> RouterArtifactRegistry:
    """Build the registry writer for the source ``raw`` configures.

    Args:
        raw: The source's config block (the writer shares it).
        storage: The store the ``object_store`` kind writes.

    Returns:
        The registry writer.

    Raises:
        AppError: ``INVALID_INPUT`` for ``none`` (nothing to write to), an unknown
            kind, or ``object_store`` with no storage or no bucket.

    """
    kind = str(raw.get("kind", RouterArtifactSourceKind.NONE))
    if kind == RouterArtifactSourceKind.OBJECT_STORE:
        return ObjectStoreRouterArtifactRegistry(*_registry(raw, storage))
    msg = f"router artifact registry kind {kind!r} cannot be written"
    raise AppError(ErrorCode.INVALID_INPUT, msg)


def _registry(
    raw: Mapping[str, object], storage: StorageClient | None
) -> tuple[StorageClient, RegistryLayout]:
    """Return the store and the layout an ``object_store`` registry block names.

    Args:
        raw: The config block.
        storage: The injected store.

    Returns:
        The store and the layout.

    Raises:
        AppError: ``INVALID_INPUT`` with no storage or no bucket.

    """
    bucket = str(raw.get("bucket", ""))
    if storage is None or not bucket:
        msg = (
            "an object_store router artifact registry needs a storage client and a bucket"
        )
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    return storage, RegistryLayout(bucket=bucket, prefix=str(raw.get("prefix", "")))


def routing_sample_sink_from_config(
    raw: Mapping[str, object],
    *,
    storage: StorageClient | None = None,
    metrics: MetricsProvider | None = None,
) -> RoutingSampleSink:
    """Build the sample sink ``raw["kind"]`` selects (``noop`` by default).

    Args:
        raw: The sink's config block (``kind``; ``bucket``, ``prefix``, ``batch_size``
            and ``max_buffer`` for ``object_store``).
        storage: The store the ``object_store`` kind writes through.
        metrics: Emits ``routed_sample_sink_total``; ``None`` emits nothing.

    Returns:
        The sample sink.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind, or ``object_store`` with no
            storage or no bucket.

    """
    kind = str(raw.get("kind", RoutingSampleSinkKind.NOOP))
    if kind == RoutingSampleSinkKind.NOOP:
        return NoopRoutingSampleSink()
    if kind == RoutingSampleSinkKind.OBJECT_STORE:
        store, settings = _object_store(raw, storage)
        return ObjectStoreRoutingSampleSink(
            store, settings, counter=_sample_counter(metrics)
        )
    msg = f"unknown routing sample sink kind: {kind!r}"
    raise AppError(ErrorCode.INVALID_INPUT, msg)


def routing_sample_source_from_config(
    raw: Mapping[str, object],
    *,
    storage: StorageClient | None = None,
    metrics: MetricsProvider | None = None,
) -> RoutingSampleSource:
    """Build the reader of the samples the sink ``raw`` configures.

    Args:
        raw: The sink's config block (the reader shares it).
        storage: The store the ``object_store`` kind reads.
        metrics: Emits ``routed_sample_sink_total{result=unreadable}``.

    Returns:
        The reader (``noop``: one that finds nothing).

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind, or ``object_store`` with no
            storage or no bucket.

    """
    kind = str(raw.get("kind", RoutingSampleSinkKind.NOOP))
    if kind == RoutingSampleSinkKind.NOOP:
        return NoRoutingSampleSource()
    if kind == RoutingSampleSinkKind.OBJECT_STORE:
        store, settings = _object_store(raw, storage)
        return ObjectStoreRoutingSampleSource(
            store, settings, counter=_sample_counter(metrics)
        )
    msg = f"unknown routing sample sink kind: {kind!r}"
    raise AppError(ErrorCode.INVALID_INPUT, msg)


def _object_store(
    raw: Mapping[str, object], storage: StorageClient | None
) -> tuple[StorageClient, SampleStoreSettings]:
    """Return the store and the settings an ``object_store`` block names.

    Args:
        raw: The config block.
        storage: The injected store.

    Returns:
        The store and the sample-store settings.

    Raises:
        AppError: ``INVALID_INPUT`` with no storage or no bucket.

    """
    bucket = str(raw.get("bucket", ""))
    if storage is None or not bucket:
        msg = "object_store routing samples need a storage client and a bucket"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    return storage, SampleStoreSettings(
        bucket=bucket,
        prefix=str(raw.get("prefix", "")),
        batch_size=int(cast("int", raw.get("batch_size", 100))),
        max_buffer=int(cast("int", raw.get("max_buffer", 10_000))),
    )


def _sample_counter(metrics: MetricsProvider | None) -> MetricCounter | None:
    """Return the sample counter, or ``None`` without metrics.

    Args:
        metrics: The metrics provider.

    Returns:
        ``routed_sample_sink_total``, or ``None``.

    """
    if metrics is None:
        return None
    return metrics.counter(SAMPLE_SINK_METRIC, "Routing sample results.", ["result"])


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
