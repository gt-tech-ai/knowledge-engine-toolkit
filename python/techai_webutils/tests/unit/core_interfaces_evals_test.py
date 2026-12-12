"""Unit tests for the eval contracts: ``EvalCase``, ``GradeResult``, ``OnlineEvalSample``.

They also cover the eval value types.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, cast

import pytest

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.dataset import EvalCase
from techai_webutils.core.interfaces.evaluator import EvalReport, EvalResult
from techai_webutils.core.interfaces.grader import EvalOutput, GradeResult
from techai_webutils.core.interfaces.online_eval import OnlineEvalSample

if TYPE_CHECKING:
    from collections.abc import Callable


def test_eval_case_rejects_empty_id_with_invalid_input() -> None:
    """Test that an eval case cannot be built without an id.

    **Why this test is important:**
      - The case id keys every result and every regression in a report; an id-less case
        would make a regression unattributable.

    **What it tests:**
      - ``EvalCase(id="")`` raises ``AppError(INVALID_INPUT)``
      - a case with an id keeps its inputs, expected values and metadata as given
    """
    with pytest.raises(AppError) as caught:
        _ = EvalCase(id="", inputs={"query": "q"}, expected={}, metadata={})

    assert caught.value.code is ErrorCode.INVALID_INPUT
    case = EvalCase(
        id="c1", inputs={"query": "q"}, expected={"answer": "a"}, metadata={"tag": "t"}
    )
    assert (case.id, case.inputs["query"], case.expected["answer"]) == ("c1", "q", "a")
    assert case.metadata == {"tag": "t"}


def test_eval_value_types_are_frozen() -> None:
    """Test that the eval value types are immutable.

    **Why this test is important:**
      - A case, an output and a grade flow through the dataset, the graders and the
        report; a mutation between them would grade one answer and report another.

    **What it tests:**
      - assigning a field on ``EvalCase``, ``EvalOutput``, ``GradeResult``, ``EvalResult``
        or ``EvalReport`` raises ``FrozenInstanceError``
    """
    grade = GradeResult(grader="g", score=1.0, passed=True, rationale="ok")
    values: list[object] = [
        EvalCase(id="c1", inputs={}, expected={}, metadata={}),
        EvalOutput(answer="a", citations=("doc-1",), trace_id="t"),
        grade,
        EvalResult(case_id="c1", grades=(grade,), passed=True, score=1.0),
        EvalReport(
            dataset_version="v",
            pass_rate=1.0,
            mean_score=1.0,
            per_grader={"g": 1.0},
            regressions=(),
        ),
    ]

    for value in values:
        assert dataclasses.is_dataclass(value)
        field = dataclasses.fields(value)[0].name
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(value, field, None)


def test_online_eval_sample_carries_no_content_and_is_tenant_scoped() -> None:
    """Test the online sample's shape: tenant-scoped, frozen and content-free.

    **Why this test is important:**
      - An online sample leaves the request path for aiops; a field holding the prompt,
        the answer or the passages would ship user content off it, and a sample with no
        org would be stored unscoped.

    **What it tests:**
      - the sample's fields are exactly the tenant labels, the trace id and the grade
      - an unknown field is a ``TypeError`` and assigning a field raises
        ``FrozenInstanceError``
      - an empty ``org_id`` raises ``AppError(INVALID_INPUT)``
    """
    grade = GradeResult(grader="g", score=1.0, passed=True, rationale="ok")
    sample = OnlineEvalSample(
        org_id="o-1",
        workspace_id="w-1",
        request_id="r-1",
        model="m",
        prompt_version="v1",
        trace_id="t",
        grade=grade,
    )

    assert [f.name for f in dataclasses.fields(sample)] == [
        "org_id",
        "workspace_id",
        "request_id",
        "model",
        "prompt_version",
        "trace_id",
        "grade",
    ]
    names = [f.name for f in dataclasses.fields(sample)]
    fields = {name: cast("object", getattr(sample, name)) for name in names}
    build = cast("Callable[..., object]", OnlineEvalSample)
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(sample, names[0], "o-2")
    with pytest.raises(TypeError):
        _ = build(**fields, answer="a")
    with pytest.raises(AppError) as caught:
        _ = dataclasses.replace(sample, org_id="")
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_a_grade_is_graded_by_default_and_abstain_builds_a_not_graded_verdict() -> None:
    """Test the not-graded state on the result types and its defaults.

    **Why this test is important:**
      - Every existing constructor must keep meaning "graded"; only a grader that
        abstains may produce a not-graded verdict, and it must never look like a pass.

    **What it tests:**
      - ``GradeResult`` and ``EvalResult`` are graded unless said otherwise
      - ``GradeResult.abstain`` has score 0.0, is not passed, is not graded and keeps its
        grader and rationale
      - an ``EvalReport`` counts ``graded`` cases (0 by default)
    """
    assert GradeResult("g", 1.0, passed=True, rationale="r").graded
    assert EvalResult(case_id="c", grades=(), passed=True, score=1.0).graded
    abstained = GradeResult.abstain("exact_match", "no reference")
    assert (abstained.grader, abstained.rationale) == ("exact_match", "no reference")
    assert (abstained.score, abstained.passed, abstained.graded) == (0.0, False, False)
    report = EvalReport(
        dataset_version="v",
        pass_rate=None,
        mean_score=None,
        per_grader={},
        regressions=(),
    )
    assert report.graded == 0
