"""Value types of the learned route classifiers.

The ``distilled`` student classifies the request's query embedding with a small head
loaded from a router artifact; the ``llm`` teacher labels the queries the student is
unsure of, after ``Route`` has returned; the ``tiered`` composition publishes each label
as a ``RoutingSample``. A teacher sample carries the embedding, never the query text;
the replay and the cold-start generator publish platform-authored samples, which may.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import cast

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

    def to_json(self) -> bytes:
        """Return the artifact as one JSON document (each layer as nested lists).

        Returns:
            The UTF-8 JSON document.

        """
        doc = {
            "version": self.version,
            "embedding_model_id": self.embedding_model_id,
            "classes": list(self.classes),
            "class_head": _layer_doc(self.class_head),
            "hidden": _layer_doc(self.hidden),
            "complexity_head": _layer_doc(self.complexity_head),
            "needs_head": _layer_doc(self.needs_head),
        }
        return json.dumps(doc, sort_keys=True).encode()

    @classmethod
    def from_json(cls, raw: bytes) -> RouterArtifact:
        """Return the artifact ``to_json`` wrote.

        Args:
            raw: The stored document.

        Returns:
            The artifact (its heads' shapes checked).

        Raises:
            AppError: ``INVALID_INPUT`` when the document is not a stored artifact.

        """
        try:
            doc = cast("dict[str, object]", json.loads(raw))
            class_head = _layer_of(doc["class_head"])
            if class_head is None:
                msg = "a router artifact needs a class head"
                raise AppError(ErrorCode.INVALID_INPUT, msg)
            return cls(
                version=str(doc["version"]),
                embedding_model_id=str(doc["embedding_model_id"]),
                classes=tuple(str(c) for c in cast("list[str]", doc["classes"])),
                class_head=class_head,
                hidden=_layer_of(doc["hidden"]),
                complexity_head=_layer_of(doc["complexity_head"]),
                needs_head=_layer_of(doc["needs_head"]),
            )
        except (ValueError, KeyError, TypeError) as exc:
            msg = "not a stored router artifact"
            raise AppError(ErrorCode.INVALID_INPUT, msg) from exc


def _layer_doc(layer: DenseLayer | None) -> dict[str, object] | None:
    """Return a layer as JSON-ready values.

    Args:
        layer: The layer, or ``None``.

    Returns:
        ``{"weights": rows, "bias": values}``, or ``None``.

    """
    if layer is None:
        return None
    return {"weights": [list(row) for row in layer.weights], "bias": list(layer.bias)}


def _layer_of(raw: object) -> DenseLayer | None:
    """Return the layer ``_layer_doc`` wrote.

    Args:
        raw: The stored layer, or ``None``.

    Returns:
        The layer, or ``None``.

    """
    if raw is None:
        return None
    doc = cast("dict[str, list[object]]", raw)
    return DenseLayer(
        weights=tuple(
            tuple(float(cast("float", w)) for w in cast("list[object]", row))
            for row in doc["weights"]
        ),
        bias=tuple(float(cast("float", b)) for b in doc["bias"]),
    )


class SampleSource(StrEnum):
    """Where a routing sample's label came from."""

    TEACHER = "teacher"
    """The LLM teacher labelled a tenant's request (never keeps the query text)."""
    REPLAY = "replay"
    """A platform-authored corpus row answered by one model (keeps its outcome)."""
    SYNTHETIC = "synthetic"
    """A platform-generated query labelled at generation (the cold-start set)."""


@dataclass(frozen=True, slots=True)
class SampleOutcome:
    """How one model did on a replayed row: the full-information label."""

    model_id: str
    """The catalog model that answered."""
    judge_score: float | None
    """The judge's score, or ``None`` when the answer was not graded."""
    success: bool
    """Whether the answer met the row's gold answer (``False`` with none)."""
    cost_usd: Decimal
    """What the call cost."""
    latency_ms: float
    """How long the call took."""


@dataclass(frozen=True, slots=True)
class RoutingSample:
    """A training label: the embedding and its label, and where both came from.

    A ``teacher`` sample labels a tenant's request and never carries the query text; a
    ``replay`` or ``synthetic`` sample is platform-authored and may keep its text, so it
    can be re-embedded when the embedding model changes.
    """

    org_id: str
    """The tenant the request came from (the sink applies its opt-in)."""
    embedding: QueryEmbedding
    """The query's embedding."""
    task_class: str
    """The label's class."""
    confidence: float
    """The labeller's confidence."""
    prompt_version: str
    """The labeller's version: the teacher prompt's, or the corpus's."""
    trigger: str
    """Why the label was made: ``low_confidence`` or ``audit`` for the teacher,
    ``replay`` or ``bootstrap`` for platform samples."""
    complexity: str = ComplexityLevel.MEDIUM
    """The label's complexity."""
    needs: tuple[str, ...] = field(default_factory=tuple)
    """The needs the labeller found, a subset of ``NEEDS``."""
    source: SampleSource = SampleSource.TEACHER
    """Where the label came from."""
    request_id: str = ""
    """The request (or corpus row) labelled; joins the sample to its decision."""
    created_at: datetime | None = None
    """When the label was made; a sink stamps the time it was published when unset."""
    contribute: bool = False
    """Whether the tenant opted in to training; a sink drops a teacher sample without
    it."""
    text: str = ""
    """The query text, for platform-authored samples only."""
    outcome: SampleOutcome | None = None
    """How the answering model did (replay samples)."""

    def __post_init__(self) -> None:
        """Refuse query text on a tenant's teacher sample.

        Raises:
            AppError: ``INVALID_INPUT`` for a ``teacher`` sample with text.

        """
        if self.source == SampleSource.TEACHER and self.text:
            msg = "a teacher sample never carries the query text"
            raise AppError(ErrorCode.INVALID_INPUT, msg)

    def to_json(self) -> bytes:
        """Return the sample as one JSON document (a ``Decimal`` as a string).

        Returns:
            The UTF-8 JSON document.

        """
        doc: dict[str, object] = {
            "org_id": self.org_id,
            "embedding": list(self.embedding.vector),
            "embedding_model_id": self.embedding.model_id,
            "task_class": self.task_class,
            "confidence": self.confidence,
            "prompt_version": self.prompt_version,
            "trigger": self.trigger,
            "complexity": str(self.complexity),
            "needs": list(self.needs),
            "source": str(self.source),
            "request_id": self.request_id,
            "created_at": None
            if self.created_at is None
            else self.created_at.isoformat(),
            "contribute": self.contribute,
            "text": self.text,
            "outcome": None if self.outcome is None else _outcome_doc(self.outcome),
        }
        return json.dumps(doc, sort_keys=True).encode()

    @classmethod
    def from_json(cls, raw: bytes) -> RoutingSample:
        """Return the sample ``to_json`` wrote.

        Args:
            raw: The stored document.

        Returns:
            The sample.

        Raises:
            AppError: ``INVALID_INPUT`` when the document is not a stored sample.

        """
        try:
            doc = cast("dict[str, object]", json.loads(raw))
            created = cast("str | None", doc["created_at"])
            outcome = cast("dict[str, object] | None", doc["outcome"])
            return cls(
                org_id=str(doc["org_id"]),
                embedding=QueryEmbedding(
                    vector=tuple(float(v) for v in cast("list[float]", doc["embedding"])),
                    model_id=str(doc["embedding_model_id"]),
                ),
                task_class=str(doc["task_class"]),
                confidence=float(cast("float", doc["confidence"])),
                prompt_version=str(doc["prompt_version"]),
                trigger=str(doc["trigger"]),
                complexity=str(doc["complexity"]),
                needs=tuple(str(n) for n in cast("list[str]", doc["needs"])),
                source=SampleSource(str(doc["source"])),
                request_id=str(doc["request_id"]),
                created_at=None if created is None else datetime.fromisoformat(created),
                contribute=bool(doc["contribute"]),
                text=str(doc["text"]),
                outcome=None if outcome is None else _outcome_of(outcome),
            )
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            msg = "not a stored routing sample"
            raise AppError(ErrorCode.INVALID_INPUT, msg) from exc


def _outcome_doc(outcome: SampleOutcome) -> dict[str, object]:
    """Return an outcome as JSON-ready values.

    Args:
        outcome: The outcome.

    Returns:
        Its fields, the cost as a string.

    """
    return {
        "model_id": outcome.model_id,
        "judge_score": outcome.judge_score,
        "success": outcome.success,
        "cost_usd": str(outcome.cost_usd),
        "latency_ms": outcome.latency_ms,
    }


def _outcome_of(doc: dict[str, object]) -> SampleOutcome:
    """Return the outcome ``_outcome_doc`` wrote.

    Args:
        doc: The stored outcome.

    Returns:
        The outcome.

    """
    score = cast("float | None", doc["judge_score"])
    return SampleOutcome(
        model_id=str(doc["model_id"]),
        judge_score=None if score is None else float(score),
        success=bool(doc["success"]),
        cost_usd=Decimal(str(doc["cost_usd"])),
        latency_ms=float(cast("float", doc["latency_ms"])),
    )
