"""Unit tests for the routing sample's provenance, opt-in and JSON codec.

A sample says where its label came from (``teacher``, ``replay``, ``synthetic``), which
request it labels and whether its tenant opted in to training. Platform-authored samples
may keep their text so they can be re-embedded; a tenant's teacher sample never does.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

import pytest
from hypothesis import given
from hypothesis import strategies as st

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.types.route_classifier import (
    QueryEmbedding,
    RoutingSample,
    SampleOutcome,
    SampleSource,
)

_EMBEDDING = QueryEmbedding(vector=(0.25, -0.5), model_id="embed-v1")
_AT = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)


def _replay() -> RoutingSample:
    """Return a replay sample with every optional field set.

    Returns:
        The sample.

    """
    return RoutingSample(
        org_id="platform",
        embedding=_EMBEDDING,
        task_class="extract",
        confidence=1.0,
        prompt_version="corpus-v3",
        trigger="replay",
        complexity="high",
        needs=("json",),
        source=SampleSource.REPLAY,
        request_id="row-12",
        created_at=_AT,
        contribute=True,
        text="List every deadline in the agreement.",
        outcome=SampleOutcome(
            model_id="model-a",
            judge_score=0.8,
            success=True,
            cost_usd=Decimal("0.0042"),
            latency_ms=950.0,
        ),
    )


def test_replay_sample_round_trips_through_json() -> None:
    """Test that a sample with every field survives ``to_json`` / ``from_json``.

    **Why this test is important:**
      - The trainer reads back exactly what the Overlord and the replay wrote; a field
        lost in the codec silently changes the training set.

    **What it tests:**
      - every field, the outcome's ``Decimal`` cost and the timestamp included
    """
    sample = _replay()

    assert RoutingSample.from_json(sample.to_json()) == sample


def test_synthetic_sample_may_keep_its_text() -> None:
    """Test that a platform-generated sample keeps the query it was generated with.

    **Why this test is important:**
      - Platform samples are re-embedded when the embedding model changes, which needs
        their text; only tenant traffic is barred from keeping it.

    **What it tests:**
      - a ``synthetic`` sample with text is built and round-trips with it
    """
    sample = RoutingSample(
        org_id="platform",
        embedding=_EMBEDDING,
        task_class="summarize",
        confidence=1.0,
        prompt_version="bootstrap-v1",
        trigger="bootstrap",
        source=SampleSource.SYNTHETIC,
        text="Summarize the planning notes.",
    )

    assert (
        RoutingSample.from_json(sample.to_json()).text == "Summarize the planning notes."
    )


def test_teacher_sample_defaults_keep_tenant_samples_out() -> None:
    """Test the defaults: a teacher sample that has not opted in, with no text.

    **Why this test is important:**
      - Opting a tenant in must be explicit; a default of ``True`` would train on every
        tenant's traffic.

    **What it tests:**
      - ``source`` is ``teacher``, ``contribute`` is false, ``text`` is empty
    """
    sample = RoutingSample(
        org_id="org-1",
        embedding=_EMBEDDING,
        task_class="lookup",
        confidence=0.4,
        prompt_version="teacher-v1",
        trigger="low_confidence",
    )

    assert (sample.source, sample.contribute, sample.text) == (
        SampleSource.TEACHER,
        False,
        "",
    )


def test_teacher_sample_refuses_query_text() -> None:
    """Test that a tenant's teacher sample cannot carry the query text.

    **Why this test is important:**
      - The query text of tenant traffic is never persisted; the type is the last place
        that promise can be kept before a sink writes it.

    **What it tests:**
      - constructing a ``teacher`` sample with text raises ``INVALID_INPUT``
    """
    with pytest.raises(AppError) as raised:
        _ = RoutingSample(
            org_id="org-1",
            embedding=_EMBEDDING,
            task_class="lookup",
            confidence=0.4,
            prompt_version="teacher-v1",
            trigger="audit",
            text="what is our refund window?",
        )

    assert raised.value.code == ErrorCode.INVALID_INPUT


@pytest.mark.parametrize(
    "raw",
    [b"not json", b"{}", b'{"source": "teacher"}', b'["a"]'],
    ids=["garbage", "empty", "partial", "array"],
)
def test_from_json_refuses_a_document_that_is_not_a_sample(raw: bytes) -> None:
    """Test that an unreadable stored line is refused with a coded error.

    **Why this test is important:**
      - A reader skips and counts bad lines; it can only do that when every malformed
        shape raises the same coded error instead of a bare ``KeyError``.

    **What it tests:**
      - garbage, an empty object, a partial object and an array each raise
        ``INVALID_INPUT``

    Args:
        raw: The stored line.

    """
    with pytest.raises(AppError) as raised:
        _ = RoutingSample.from_json(raw)

    assert raised.value.code == ErrorCode.INVALID_INPUT


@given(
    task_class=st.sampled_from(["lookup", "extract", "synthesis"]),
    trigger=st.sampled_from(["low_confidence", "audit"]),
    contribute=st.booleans(),
)
def test_teacher_sample_json_never_holds_text(
    *, task_class: str, trigger: str, contribute: bool
) -> None:
    """Property: no teacher sample's stored document carries text.

    **Why this test is important:**
      - Whatever the label, the opt-in or the query, a teacher sample written to the
        store must not hold the question it labels.

    **What it tests:**
      - the JSON's ``text`` is empty for every generated teacher sample, whatever its
        class, trigger or opt-in

    Args:
        task_class: The label's class.
        trigger: Why the teacher ran.
        contribute: The tenant's opt-in.

    """
    sample = RoutingSample(
        org_id="org-1",
        embedding=_EMBEDDING,
        task_class=task_class,
        confidence=0.5,
        prompt_version="teacher-v1",
        trigger=trigger,
        contribute=contribute,
    )

    doc = cast("dict[str, object]", json.loads(sample.to_json()))

    assert (doc["source"], doc["text"]) == ("teacher", "")
