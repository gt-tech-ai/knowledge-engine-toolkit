"""Builds the learned route classifiers (``distilled``, ``llm``, ``tiered``) from config.

Imported lazily by ``route_classifier_from_config`` (it pulls numpy). The config block
is the classifier's own mapping::

    kind: tiered
    distilled: {live: "<artifact version>", refresh_s: 300}
    tiered: {threshold: 0.6, margin: 0.1}
    teacher: {audit_rate: 0.02, max_concurrency: 2, queue_size: 100,
              timeout_ms: 10000, max_calls_per_minute: 60}
    metric_prefix: overlord

Each learned kind needs the collaborators in ``RouteLearningDependencies``; the
composition root passes them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from techai_webutils.clients.model_gateway.routed.classifier.distilled import (
    CLASSIFIER_EVENTS_METRIC,
    DistilledRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.llm import (
    LlmRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.tiered import (
    TieredParts,
    TieredRouteClassifier,
    TieredSettings,
)
from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Mapping

    from techai_webutils.core.interfaces.llm import LLMProvider
    from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
    from techai_webutils.core.interfaces.routing import (
        RouteClassifier,
        RoutePlanCache,
        RouterArtifactSource,
        RoutingSampleSink,
    )
    from techai_webutils.core.types.routing import Route


@dataclass(frozen=True, slots=True)
class RouteLearningDependencies:
    """What the learned classifiers are built over (passed by the composition root)."""

    artifacts: RouterArtifactSource
    """The router artifact registry (``distilled``, ``tiered``)."""
    teacher: LLMProvider | None = None
    """The teacher model (``llm``, ``tiered``)."""
    hints: RoutePlanCache | None = None
    """Where conversation class hints are kept (``tiered``)."""
    samples: RoutingSampleSink | None = None
    """Where the teacher's labels go (``tiered``)."""
    metrics: MetricsProvider | None = None
    """Emits the classifier counters; ``None`` emits nothing."""


@dataclass(frozen=True, slots=True)
class LearnedBase:
    """The tiers every learned kind starts from, and its collaborators."""

    stub: RouteClassifier
    """The step's own route."""
    inline: RouteClassifier
    """The cold-start inline classifier (``embedding`` when configured, else stub)."""
    routes: Mapping[str, Route]
    """The route catalog."""
    learning: RouteLearningDependencies | None
    """The collaborators; ``None`` fails the build."""


def _block(raw: Mapping[str, object], name: str) -> Mapping[str, object]:
    """Return ``raw[name]`` as a mapping (absent: empty).

    Args:
        raw: The classifier block.
        name: The sub-block's key.

    Returns:
        The sub-block.

    Raises:
        AppError: ``INVALID_INPUT`` when the value is not a mapping.

    """
    value = raw.get(name, {})
    if not isinstance(value, dict):
        msg = f"classifier.{name} must be a mapping"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    items = cast("dict[object, object]", value).items()
    return {str(key): field for key, field in items}


def _number(block: Mapping[str, object], key: str, default: float) -> float:
    """Return ``block[key]`` as a number (absent: ``default``).

    Args:
        block: A sub-block.
        key: The field.
        default: Its default.

    Returns:
        The number.

    Raises:
        AppError: ``INVALID_INPUT`` when the value is not a number.

    """
    value = block.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        msg = f"classifier field {key!r} must be a number"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    return float(value)


def _events(learning: RouteLearningDependencies) -> MetricCounter | None:
    """Return the classifier events counter, or ``None`` without metrics.

    Args:
        learning: The collaborators.

    Returns:
        ``routed_classifier_events_total``, labelled by ``event``.

    """
    if learning.metrics is None:
        return None
    return learning.metrics.counter(
        CLASSIFIER_EVENTS_METRIC, "Route classifier events.", ["event"]
    )


def _distilled(
    raw: Mapping[str, object], base: LearnedBase, learning: RouteLearningDependencies
) -> DistilledRouteClassifier:
    """Build the student over the registry, falling back to the inline classifier.

    Args:
        raw: The classifier block.
        base: The base tiers.
        learning: The collaborators.

    Returns:
        The distilled classifier.

    """
    block = _block(raw, "distilled")
    return DistilledRouteClassifier(
        learning.artifacts,
        base.inline,
        live_version=str(block.get("live", "")),
        refresh_s=_number(block, "refresh_s", 300.0),
        events=_events(learning),
    )


def _teacher(
    base: LearnedBase, learning: RouteLearningDependencies
) -> LlmRouteClassifier:
    """Build the teacher over the configured LLM.

    Args:
        base: The base tiers.
        learning: The collaborators.

    Returns:
        The LLM classifier.

    Raises:
        AppError: ``INVALID_INPUT`` without a teacher LLM.

    """
    if learning.teacher is None:
        msg = "llm route classifier requires a teacher LLM"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    return LlmRouteClassifier(
        base.routes,
        learning.teacher,
        base.stub,
        events=_events(learning),
    )


def _settings(raw: Mapping[str, object]) -> TieredSettings:
    """Read the tiered and teacher knobs.

    Args:
        raw: The classifier block.

    Returns:
        The settings, defaulted per field.

    """
    tiered, teacher, default = (
        _block(raw, "tiered"),
        _block(raw, "teacher"),
        TieredSettings(),
    )
    return TieredSettings(
        threshold=_number(tiered, "threshold", default.threshold),
        margin=_number(tiered, "margin", default.margin),
        audit_rate=_number(teacher, "audit_rate", default.audit_rate),
        max_concurrency=int(_number(teacher, "max_concurrency", default.max_concurrency)),
        queue_size=int(_number(teacher, "queue_size", default.queue_size)),
        timeout_s=_number(teacher, "timeout_ms", default.timeout_s * 1000) / 1000,
        max_calls_per_minute=int(
            _number(teacher, "max_calls_per_minute", default.max_calls_per_minute)
        ),
        metric_prefix=str(raw.get("metric_prefix", default.metric_prefix)),
    )


def learned_classifier_from_config(
    kind: str, raw: Mapping[str, object], base: LearnedBase
) -> RouteClassifier:
    """Build the learned classifier ``kind`` names.

    Args:
        kind: ``distilled``, ``llm`` or ``tiered``.
        raw: The classifier block.
        base: The stub and inline tiers, the route catalog and the collaborators.

    Returns:
        The classifier.

    Raises:
        AppError: ``INVALID_INPUT`` without the collaborators a kind needs.

    """
    learning = _learning(base, kind)
    if kind == "distilled":
        return _distilled(raw, base, learning)
    if kind == "llm":
        return _teacher(base, learning)
    if learning.hints is None or learning.samples is None:
        msg = "tiered route classifier requires a hint cache and a sample sink"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    parts = TieredParts(
        distilled=_distilled(raw, base, learning),
        embedding=base.inline,
        teacher=_teacher(base, learning),
        hints=learning.hints,
        sink=learning.samples,
    )
    return TieredRouteClassifier(parts, _settings(raw), metrics=learning.metrics)


def _learning(base: LearnedBase, kind: str) -> RouteLearningDependencies:
    """Return the collaborators, or fail the build when there are none.

    Args:
        base: The base tiers.
        kind: The kind being built (for the message).

    Returns:
        The collaborators.

    Raises:
        AppError: ``INVALID_INPUT`` when none were passed.

    """
    if base.learning is None:
        msg = f"{kind} route classifier requires learning dependencies"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    return base.learning
