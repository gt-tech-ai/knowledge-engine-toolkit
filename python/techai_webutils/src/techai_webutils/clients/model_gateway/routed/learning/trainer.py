"""Fitting a ``distilled`` classifier head from labelled query embeddings.

``RouterTrainerKind`` selects the learner: ``stub`` fits the class prior (every weight
zero, each bias the log share of its class), ``distilled`` fits the head the ``distilled``
classifier loads, and ``learned`` (the per-model router) is reserved and refused. The
distilled fit is weighted multinomial logistic regression for the class and complexity
heads and one logistic regression per need, over the raw embedding (no hidden layer),
trained by full-batch gradient descent with L2 regularisation. The initial weights come
from a seeded generator, so a fit on the same rows and seed is reproducible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol, cast, final, override

import numpy as np

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.types.route_classifier import (
    COMPLEXITY_LEVELS,
    NEEDS,
    DenseLayer,
    RouterArtifact,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from numpy.typing import NDArray

_INIT_SCALE = 0.01
"""The standard deviation of the seeded initial weights."""


@dataclass(frozen=True, slots=True)
class TrainingRow:
    """One labelled embedding."""

    vector: tuple[float, ...]
    """The query embedding."""
    task_class: str
    """The label's class."""
    complexity: str
    """The label's complexity (a ``COMPLEXITY_LEVELS`` value)."""
    needs: tuple[str, ...] = field(default_factory=tuple)
    """The label's needs, a subset of ``NEEDS``."""
    weight: float = 1.0
    """How much the row counts (its source's weight)."""


@dataclass(frozen=True, slots=True)
class TrainerSettings:
    """The fit's hyperparameters."""

    seed: int = 0
    """Seeds the initial weights."""
    epochs: int = 200
    """Full-batch gradient steps."""
    learning_rate: float = 0.5
    """The step size."""
    l2: float = 1e-4
    """The L2 penalty on the weights."""


class RouterTrainer(Protocol):
    """Fits a classifier head from labelled embeddings."""

    def fit(
        self,
        rows: Sequence[TrainingRow],
        *,
        classes: tuple[str, ...],
        embedding_model_id: str,
        version: str,
        settings: TrainerSettings,
    ) -> RouterArtifact:
        """Return the head fitted to ``rows``.

        Args:
            rows: The labelled embeddings (all of one model's dimension).
            classes: The task classes, in the class head's output order.
            embedding_model_id: The model the embeddings came from.
            version: The artifact's version.
            settings: The hyperparameters.

        Returns:
            The fitted artifact.

        """
        ...


class RouterTrainerKind(StrEnum):
    """The learners a training run may select."""

    STUB = "stub"
    """Fits the class prior: the head always answers the most common class."""
    DISTILLED = "distilled"
    """Fits the distilled student's class, complexity and needs heads."""
    LEARNED = "learned"
    """The per-model router: reserved, refused until it is built."""


def router_trainer_from_config(raw: Mapping[str, object]) -> RouterTrainer:
    """Build the trainer ``raw["kind"]`` selects (``stub`` by default).

    Args:
        raw: The trainer's config block.

    Returns:
        The trainer.

    Raises:
        AppError: ``INVALID_INPUT`` for ``learned`` (reserved) or an unknown kind.

    """
    kind = str(raw.get("kind", RouterTrainerKind.STUB))
    if kind == RouterTrainerKind.STUB:
        return PriorTrainer()
    if kind == RouterTrainerKind.DISTILLED:
        return DistilledTrainer()
    msg = f"router trainer kind {kind!r} is not built (stub, distilled)"
    raise AppError(ErrorCode.INVALID_INPUT, msg)


@final
class PriorTrainer(RouterTrainer):
    """Fits the class prior (the ``stub`` kind)."""

    @override
    def fit(
        self,
        rows: Sequence[TrainingRow],
        *,
        classes: tuple[str, ...],
        embedding_model_id: str,
        version: str,
        settings: TrainerSettings,
    ) -> RouterArtifact:
        """Return a head whose class logits are the log class shares.

        Args:
            rows: The labelled embeddings.
            classes: The task classes.
            embedding_model_id: The embeddings' model.
            version: The artifact's version.
            settings: Unused: the prior has no hyperparameters.

        Returns:
            The prior head.

        """
        del settings
        _, labels, weights = _matrices(rows, classes)
        share = (labels * weights[:, None]).sum(axis=0) + 1.0
        bias = np.log(share / share.sum())
        zero = np.zeros((len(classes), len(rows[0].vector)))
        return RouterArtifact(
            version=version,
            embedding_model_id=embedding_model_id,
            classes=classes,
            class_head=_layer(zero, bias),
        )


@final
class DistilledTrainer(RouterTrainer):
    """Fits the distilled student's heads by weighted logistic regression."""

    @override
    def fit(
        self,
        rows: Sequence[TrainingRow],
        *,
        classes: tuple[str, ...],
        embedding_model_id: str,
        version: str,
        settings: TrainerSettings,
    ) -> RouterArtifact:
        """Return the class, complexity and needs heads fitted to ``rows``.

        Args:
            rows: The labelled embeddings.
            classes: The task classes, in output order.
            embedding_model_id: The embeddings' model.
            version: The artifact's version.
            settings: The hyperparameters.

        Returns:
            The fitted artifact.

        Raises:
            AppError: ``INVALID_INPUT`` for no rows, ragged vectors, or a class,
                complexity or need outside its listed values.

        """
        x, labels, weights = _matrices(rows, classes)
        fit = _Fit(
            x,
            weights / weights.sum(),
            settings,
            np.random.default_rng(settings.seed),
            len(rows[0].vector),
        )
        levels = tuple(str(level) for level in COMPLEXITY_LEVELS)
        complexity = _one_hot([r.complexity for r in rows], levels)
        unknown = sorted({need for r in rows for need in r.needs} - set(NEEDS))
        if unknown:
            msg = f"training needs outside {list(NEEDS)}: {unknown}"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        needs = np.array(
            [[float(need in r.needs) for need in NEEDS] for r in rows], dtype=np.float64
        )
        return RouterArtifact(
            version=version,
            embedding_model_id=embedding_model_id,
            classes=classes,
            class_head=fit.head(labels, classes, softmax=True),
            complexity_head=fit.head(complexity, levels, softmax=True),
            needs_head=fit.head(needs, NEEDS, softmax=False),
        )


def _matrices(
    rows: Sequence[TrainingRow], classes: tuple[str, ...]
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
    """Return the features, the one-hot classes and the row weights.

    Args:
        rows: The labelled embeddings.
        classes: The task classes.

    Returns:
        ``(x, labels, weights)``.

    Raises:
        AppError: ``INVALID_INPUT`` for no rows, ragged vectors, or a class not listed.

    """
    if not rows:
        msg = "a router head needs at least one training row"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    unknown = sorted({r.task_class for r in rows} - set(classes))
    if unknown or len({len(r.vector) for r in rows}) != 1:
        msg = f"training rows must share one dimension and a listed class: {unknown}"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    x = np.array([r.vector for r in rows], dtype=np.float64)
    weights = np.array([r.weight for r in rows], dtype=np.float64)
    return x, _one_hot([r.task_class for r in rows], classes), weights


def _one_hot(values: Sequence[str], order: tuple[str, ...]) -> NDArray[np.float64]:
    """Return one row per value with a 1 in its position in ``order``.

    Args:
        values: The labels.
        order: The output order.

    Returns:
        The one-hot matrix.

    Raises:
        AppError: ``INVALID_INPUT`` for a label outside ``order`` (an all-zero target
            row would train the head toward no label without saying so).

    """
    index = {name: i for i, name in enumerate(order)}
    unknown = sorted(set(values) - set(index))
    if unknown:
        msg = f"training labels outside {list(order)}: {unknown}"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    out = np.zeros((len(values), len(order)), dtype=np.float64)
    for row, value in enumerate(values):
        out[row, index[value]] = 1.0
    return out


@dataclass(frozen=True, slots=True)
class _Fit:
    """What every head of one fit shares: the features, row shares and the generator."""

    x: NDArray[np.float64]
    """The features (rows by inputs)."""
    share: NDArray[np.float64]
    """Each row's weight over the total."""
    settings: TrainerSettings
    """The hyperparameters."""
    rng: np.random.Generator
    """The seeded generator the initial weights come from."""
    inputs: int
    """The embedding dimension."""

    def head(
        self, targets: NDArray[np.float64], labels: tuple[str, ...], *, softmax: bool
    ) -> DenseLayer:
        """Fit one head by full-batch gradient descent.

        Args:
            targets: The targets (rows by outputs).
            labels: The outputs, in order.
            softmax: One softmax over the outputs (``True``) or a sigmoid per output.

        Returns:
            The fitted layer.

        """
        x, settings = self.x, self.settings
        outputs = len(labels)
        w = self.rng.normal(0.0, _INIT_SCALE, size=(outputs, self.inputs))
        b = np.zeros(outputs)
        for _ in range(settings.epochs):
            logits = x @ w.T + b
            if softmax:
                shifted = np.exp(logits - logits.max(axis=1, keepdims=True))
                probs = shifted / shifted.sum(axis=1, keepdims=True)
            else:
                probs = 1.0 / (1.0 + np.exp(-logits))
            error = (probs - targets) * self.share[:, None]
            w -= settings.learning_rate * (error.T @ x + settings.l2 * w)
            b -= settings.learning_rate * error.sum(axis=0)
        return _layer(w, b)


def _layer(w: NDArray[np.float64], b: NDArray[np.float64]) -> DenseLayer:
    """Return a dense layer of plain floats.

    Args:
        w: The weights (outputs by inputs).
        b: The bias.

    Returns:
        The layer.

    """
    rows = cast("list[list[float]]", w.tolist())
    return DenseLayer(
        weights=tuple(tuple(row) for row in rows),
        bias=tuple(cast("list[float]", b.tolist())),
    )
