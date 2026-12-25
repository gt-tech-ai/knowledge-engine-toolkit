"""Unit tests for the distilled-head trainer and the off-policy (SNIPS) estimate.

The trainer fits a head the ``distilled`` classifier then loads; each test checks the
fitted artifact by classifying with that classifier, the consumer the head is for.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from techai_webutils.clients.model_gateway.routed.classifier.distilled import (
    DistilledRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.stub import (
    StubRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.learning.offpolicy import (
    LoggedDecision,
    snips_by_class,
)
from techai_webutils.clients.model_gateway.routed.learning.trainer import (
    RouterTrainerKind,
    TrainerSettings,
    TrainingRow,
    router_trainer_from_config,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.model_gateway import RouteContext
from techai_webutils.core.types.route_classifier import QueryEmbedding, RouterArtifact

_CLASSES = ("lookup", "extract")
_MODEL = "embed-v1"
_ZERO = 1e-12
"""Below this a weight counts as zero."""
_SNIPS_TOLERANCE = 0.05
"""How close the estimate must come to the known policy value."""


def _rows() -> list[TrainingRow]:
    """Return a separable two-class set: ``lookup`` on axis 0, ``extract`` on axis 1.

    Returns:
        The rows (``extract`` rows need JSON and are high complexity).

    """
    rows: list[TrainingRow] = []
    for i in range(20):
        jitter = 0.01 * i
        rows.extend((
            TrainingRow((1.0, jitter), "lookup", "low", ()),
            TrainingRow((jitter, 1.0), "extract", "high", ("json",)),
        ))
    return rows


async def _classify(artifact: RouterArtifact, vector: tuple[float, ...]) -> str:
    """Return the class the distilled classifier picks with ``artifact`` live.

    Args:
        artifact: The fitted head.
        vector: The query embedding.

    Returns:
        The class.

    """
    source = MagicMock()
    source.load = AsyncMock(
        side_effect=lambda v: artifact if v == artifact.version else None
    )
    classifier = DistilledRouteClassifier(
        source,
        StubRouteClassifier(frozenset(_CLASSES), "lookup"),
        live_version=artifact.version,
    )
    await classifier.refresh()
    verdict = await classifier.classify(
        RouteContext(step="generate"),
        "",
        embedding=QueryEmbedding(vector=vector, model_id=_MODEL),
    )
    return verdict.route


@pytest.mark.asyncio
async def test_distilled_trainer_fits_a_head_the_classifier_uses() -> None:
    """Test that the fitted head separates the classes it was trained on.

    **Why this test is important:**
      - The trainer's only consumer is the distilled classifier; a head with the wrong
        shape or orientation would load and then route everything to one class.

    **What it tests:**
      - the fitted artifact names the classes and embedding model, and the classifier
        picks ``lookup`` near axis 0 and ``extract`` near axis 1
    """
    trainer = router_trainer_from_config({"kind": RouterTrainerKind.DISTILLED})

    artifact = trainer.fit(
        _rows(),
        classes=_CLASSES,
        embedding_model_id=_MODEL,
        version="v1",
        settings=TrainerSettings(seed=7, epochs=300, learning_rate=0.5),
    )

    assert (artifact.classes, artifact.embedding_model_id) == (_CLASSES, _MODEL)
    assert await _classify(artifact, (0.9, 0.1)) == "lookup"
    assert await _classify(artifact, (0.1, 0.9)) == "extract"


def test_training_is_reproducible_for_rows_and_seed() -> None:
    """Test that the same rows and seed fit the same head.

    **Why this test is important:**
      - A promoted head must be rebuildable from its manifest and seed for an audit.

    **What it tests:**
      - two fits with seed 7 are equal; a fit with seed 8 differs
    """
    trainer = router_trainer_from_config({"kind": "distilled"})

    def fit(seed: int) -> RouterArtifact:
        return trainer.fit(
            _rows(),
            classes=_CLASSES,
            embedding_model_id=_MODEL,
            version="v1",
            settings=TrainerSettings(seed=seed, epochs=20),
        )

    assert fit(7) == fit(7)
    assert fit(7) != fit(8)


def test_row_weights_change_the_fit() -> None:
    """Test that a row's weight moves the head (source weights reach the loss).

    **Why this test is important:**
      - Real traffic must come to outweigh the synthetic bootstrap set; a weight the
        trainer ignores would keep the cold-start labels in charge forever.

    **What it tests:**
      - up-weighting the ``extract`` rows changes the fitted class head
    """
    trainer = router_trainer_from_config({"kind": "distilled"})
    heavy = [
        TrainingRow(r.vector, r.task_class, r.complexity, r.needs, 5.0)
        if r.task_class == "extract"
        else r
        for r in _rows()
    ]
    settings = TrainerSettings(seed=1, epochs=10)

    even = trainer.fit(
        _rows(),
        classes=_CLASSES,
        embedding_model_id=_MODEL,
        version="v",
        settings=settings,
    )
    skewed = trainer.fit(
        heavy, classes=_CLASSES, embedding_model_id=_MODEL, version="v", settings=settings
    )

    assert even.class_head != skewed.class_head


def test_trainer_kinds_refuse_learned_and_bad_input() -> None:
    """Test the trainer factory and the fit's input checks.

    **Why this test is important:**
      - The ``learned`` router is reserved; selecting it must fail loudly rather than
        ship a head nobody built. An empty set, or a row whose class, complexity or
        need is not a listed value, would fit a meaningless head (an unknown label
        would train toward an all-zero target without saying so).

    **What it tests:**
      - ``learned`` and an unknown kind raise ``INVALID_INPUT``; ``stub`` fits the class
        prior; an empty set or an unlisted class, complexity or need raises
        ``INVALID_INPUT``
    """
    stub = router_trainer_from_config({"kind": "stub"}).fit(
        _rows(),
        classes=_CLASSES,
        embedding_model_id=_MODEL,
        version="v0",
        settings=TrainerSettings(),
    )
    distilled = router_trainer_from_config({"kind": "distilled"})

    assert all(abs(w) < _ZERO for row in stub.class_head.weights for w in row)
    for kind in (RouterTrainerKind.LEARNED, "forest"):
        with pytest.raises(AppError) as raised:
            _ = router_trainer_from_config({"kind": kind})
        assert raised.value.code == ErrorCode.INVALID_INPUT
    for rows in (
        [],
        [TrainingRow((1.0, 0.0), "synthesis", "low", ())],
        [TrainingRow((1.0, 0.0), "lookup", "extreme", ())],
        [TrainingRow((1.0, 0.0), "lookup", "low", ("telepathy",))],
    ):
        with pytest.raises(AppError) as raised:
            _ = distilled.fit(
                rows,
                classes=_CLASSES,
                embedding_model_id=_MODEL,
                version="v",
                settings=TrainerSettings(),
            )
        assert raised.value.code == ErrorCode.INVALID_INPUT


def test_snips_estimate_on_known_logged_policy() -> None:
    """Test that SNIPS recovers the value of a target policy from logged decisions.

    **Why this test is important:**
      - The Phase 3 go/no-go is this number; a biased estimator would promise a gain
        the learned router cannot deliver.

    **What it tests:**
      - logs from a 50/50 policy over two models with rewards 1.0 (model a) and 0.2
        (model b) estimate the "always a" policy at 1.0 and "always b" at 0.2, with the
        effective sample size of the matching rows
    """
    logged = [
        LoggedDecision("lookup", model, 0.5, reward, served_rank=0)
        for _ in range(50)
        for model, reward in (("a", 1.0), ("b", 0.2))
    ]

    always_a = snips_by_class(logged, target=lambda _cls: "a")["lookup"]
    always_b = snips_by_class(logged, target=lambda _cls: "b")["lookup"]

    assert always_a.value == pytest.approx(1.0, abs=_SNIPS_TOLERANCE)
    assert always_b.value == pytest.approx(0.2, abs=_SNIPS_TOLERANCE)
    assert always_a.ess == pytest.approx(50.0)
    assert always_a.rows == len(logged)


def test_offpolicy_excludes_failover_rows_and_reports_ess_per_class() -> None:
    """Test that failover rows and unusable propensities never enter the estimate.

    **Why this test is important:**
      - A row served at rank > 0 was not the ranker's choice, and a zero propensity
        would divide by zero; either would bias the estimate.

    **What it tests:**
      - rows at ``served_rank`` 1 or with propensity 0 are dropped; each class gets its
        own estimate and effective sample size
    """
    logged = [
        LoggedDecision("lookup", "a", 0.5, 1.0, served_rank=0),
        LoggedDecision("lookup", "a", 0.5, 0.0, served_rank=1),
        LoggedDecision("lookup", "a", 0.0, 0.0, served_rank=0),
        LoggedDecision("extract", "b", 0.25, 0.5, served_rank=0),
    ]

    estimates = snips_by_class(logged, target=lambda cls: "a" if cls == "lookup" else "b")

    assert {cls: (e.value, e.ess, e.rows) for cls, e in estimates.items()} == {
        "lookup": (1.0, 1.0, 1),
        "extract": (0.5, 1.0, 1),
    }
