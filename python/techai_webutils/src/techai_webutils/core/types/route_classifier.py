"""Value types of the learned route classifiers (ADR-0096 Amendment A2).

The ``distilled`` student classifies the request's query embedding with a small head
loaded from a router artifact; the ``llm`` teacher labels the queries the student is
unsure of, after ``Route`` has returned; the ``tiered`` composition publishes each label
as a ``RoutingSample``. A sample carries the embedding, never the query text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from techai_webutils.core.errors import AppError, ErrorCode


class ComplexityLevel(StrEnum):
    """The complexity labels a classifier may return."""

    LOW = "low"
    """A direct answer."""
    MEDIUM = "medium"
    """The default."""
    HIGH = "high"
    """A multi-step or analytical task."""


COMPLEXITY_LEVELS: tuple[ComplexityLevel, ...] = tuple(ComplexityLevel)
"""Every complexity label, in a complexity head's output order."""

NEEDS: tuple[str, ...] = ("tools", "json", "vision", "long_context", "reasoning")
"""The five needs, in a needs head's output order (``PlanRequirements``'s fields)."""


@dataclass(frozen=True, slots=True)
class QueryEmbedding:
    """The query's embedding as the caller computed it, and the model that did."""

    vector: tuple[float, ...]
    """The embedding."""
    model_id: str
    """The embedding model; a head is applied only to vectors from its own model."""


@dataclass(frozen=True, slots=True)
class ShadowClassification:
    """A shadow artifact's verdict on the same request; recorded, never acted on."""

    route: str
    """The class the shadow head chose."""
    confidence: float
    """Its confidence."""
    artifact_version: str
    """The shadow artifact's version."""


@dataclass(frozen=True, slots=True)
class DenseLayer:
    """One dense layer of a head: ``weights @ x + bias``."""

    weights: tuple[tuple[float, ...], ...]
    """One row per output, one column per input."""
    bias: tuple[float, ...]
    """One per output."""

    def __post_init__(self) -> None:
        """Check every row has the same width and there is one bias per row.

        Raises:
            AppError: ``INVALID_INPUT`` for a ragged matrix or a bias of another length.

        """
        widths = {len(row) for row in self.weights}
        if len(widths) > 1 or len(self.bias) != len(self.weights):
            msg = "dense layer: ragged weights or a bias of another length"
            raise AppError(ErrorCode.INVALID_INPUT, msg)

    @property
    def inputs(self) -> int:
        """How many inputs the layer reads (0 for an empty layer)."""
        return len(self.weights[0]) if self.weights else 0

    @property
    def outputs(self) -> int:
        """How many outputs the layer writes."""
        return len(self.weights)


@dataclass(frozen=True, slots=True)
class RouterArtifact:
    """A trained classifier head, loaded by version from the router artifact registry.

    The architecture is the artifact's: an optional ReLU hidden layer, then three heads
    over the same features — the task class (softmax over ``classes``), the complexity
    (softmax over ``COMPLEXITY_LEVELS``) and the five needs (a sigmoid each).
    """

    version: str
    """The artifact's registry version."""
    embedding_model_id: str
    """The embedding model the head was trained on."""
    classes: tuple[str, ...]
    """The task classes, in the class head's output order."""
    class_head: DenseLayer
    """Logits over ``classes``."""
    hidden: DenseLayer | None = None
    """An optional ReLU layer before the heads."""
    complexity_head: DenseLayer | None = None
    """Logits over ``COMPLEXITY_LEVELS``; ``None``: complexity is not predicted."""
    needs_head: DenseLayer | None = None
    """One logit per need, in ``NEEDS`` order; ``None``: the needs are not predicted."""

    def __post_init__(self) -> None:
        """Check the heads fit together.

        Raises:
            AppError: ``INVALID_INPUT`` when a head's shape does not match.

        """
        features = self.hidden.outputs if self.hidden else self.class_head.inputs
        heads = [self.class_head, self.complexity_head, self.needs_head]
        sizes = [len(self.classes), len(COMPLEXITY_LEVELS), len(NEEDS)]
        for head, size in zip(heads, sizes, strict=True):
            if head is not None and (head.outputs != size or head.inputs != features):
                msg = f"router artifact {self.version!r}: a head does not fit"
                raise AppError(ErrorCode.INVALID_INPUT, msg)


@dataclass(frozen=True, slots=True)
class RoutingSample:
    """A training label the teacher produced; the query text is never part of it."""

    org_id: str
    """The tenant the request came from (the sink applies its opt-in)."""
    embedding: QueryEmbedding
    """The query's embedding."""
    task_class: str
    """The teacher's class."""
    confidence: float
    """The teacher's confidence."""
    prompt_version: str
    """The teacher prompt's version."""
    trigger: str
    """Why the teacher ran: ``low_confidence`` or ``audit``."""
    complexity: str = ComplexityLevel.MEDIUM
    """The teacher's complexity."""
    needs: tuple[str, ...] = field(default_factory=tuple)
    """The needs the teacher found, a subset of ``NEEDS``."""
