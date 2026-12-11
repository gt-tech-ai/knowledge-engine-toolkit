"""Unit tests for the abstention decorator over a grader."""

from __future__ import annotations

from typing import cast
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from techai_webutils.clients.grader.abstention import (
    EXPECTED_ABSTAIN_KEY,
    AbstentionGrader,
)
from techai_webutils.core.interfaces.dataset import EvalCase
from techai_webutils.core.interfaces.grader import EvalOutput, Grader, GradeResult

_INNER_VERDICT = GradeResult(
    grader="composite", score=0.5, passed=False, rationale="inner"
)
"""What the wrapped grader returns: a half score that must not decide an abstention."""


def _case(expected: dict[str, str]) -> EvalCase:
    """Return a case with ``expected`` as its reference values.

    Args:
        expected: The case's reference values.

    Returns:
        The eval case.

    """
    return EvalCase(id="q-1", inputs={"query": "q"}, expected=expected, metadata={})


def _output(*citations: str) -> EvalOutput:
    """Return an answer citing ``citations``.

    Args:
        *citations: The ids the answer cites.

    Returns:
        The system output.

    """
    return EvalOutput(answer="I could not find that.", citations=citations, trace_id="")


def _inner() -> tuple[Grader, AsyncMock]:
    """Return a mocked inner grader returning ``_INNER_VERDICT``.

    Returns:
        The grader and its mocked ``grade``.

    """
    inner = cast("MagicMock", create_autospec(Grader, instance=True))
    grade = cast("AsyncMock", inner.grade)
    grade.return_value = _INNER_VERDICT
    return cast("Grader", inner), grade


@pytest.mark.asyncio
async def test_grade_expected_abstention_with_nothing_cited_passes() -> None:
    """A correct abstention scores 1.0 whatever the wrapped grader would say.

    Why this test is important:
      - a composite that requires a citation marker capped a correct abstention at 0.5,
        so the grader penalized the right behavior and a test set could not gate on it.

    What it tests:
      - a case expecting abstention, answered with no citations, passes at 1.0 under the
        wrapped grader's name, and the wrapped grader is not asked.
    """
    inner, grade = _inner()
    grader = AbstentionGrader(inner, name="composite")

    verdict = await grader.grade(_case({EXPECTED_ABSTAIN_KEY: "true"}), _output())

    assert (verdict.grader, verdict.score, verdict.passed) == ("composite", 1.0, True)
    grade.assert_not_awaited()


@pytest.mark.asyncio
async def test_grade_expected_abstention_that_cites_fails() -> None:
    """An answer that cites where it should have abstained fails at 0.

    Why this test is important:
      - an abstention case exists to catch an answer drawn from the wrong documents; a
        cited answer there is the failure it guards against.

    What it tests:
      - a case expecting abstention, answered with a citation, fails at 0.0.
    """
    grader = AbstentionGrader(_inner()[0], name="composite")

    verdict = await grader.grade(_case({EXPECTED_ABSTAIN_KEY: "true"}), _output("doc-6"))

    assert (verdict.score, verdict.passed) == (0.0, False)


@pytest.mark.asyncio
async def test_grade_other_cases_are_graded_by_the_wrapped_grader() -> None:
    """A case that does not expect abstention keeps the wrapped grader's verdict.

    Why this test is important:
      - the decorator wraps every configured grader, so it must change nothing else.

    What it tests:
      - with no abstain flag, or the flag "false", the wrapped grader's verdict returns
        unchanged.
    """
    grader = AbstentionGrader(_inner()[0], name="composite")

    plain = await grader.grade(_case({"reference_answer": "a"}), _output())
    unflagged = await grader.grade(_case({EXPECTED_ABSTAIN_KEY: "false"}), _output())

    assert plain == _INNER_VERDICT
    assert unflagged == _INNER_VERDICT
