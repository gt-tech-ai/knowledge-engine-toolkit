"""Unit tests for the deterministic ``code`` grader and its checks.

The checks are pure functions of an eval case and an output, so no double is needed: each
test builds the grader through ``grader_from_config`` and grades hand-built outputs.
"""

from __future__ import annotations

import builtins
import json
import socket
import time
from typing import TYPE_CHECKING

import pytest

from techai_webutils.clients.grader import GraderConfig, GraderKind, grader_from_config
from techai_webutils.clients.grader.code import CheckName, CheckSpec
from techai_webutils.clients.grader.code.grader import code_grader_from_checks
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.dataset import EvalCase
from techai_webutils.core.interfaces.grader import EvalOutput

if TYPE_CHECKING:
    from collections.abc import Mapping

    from techai_webutils.core.interfaces.grader import GradeResult

_HALF = 0.5
"""Half marks: one of two checks passed."""
_MAX_GRADE_SECONDS = 0.001
"""The hermetic budget for one grade (1 ms)."""
_SCHEMA = json.dumps({
    "type": "object",
    "required": ["total"],
    "properties": {"total": {"type": "number"}},
})


def _case(**expected: str) -> EvalCase:
    """Return a case whose ``expected`` values are ``expected``.

    Args:
        **expected: The reference values the checks compare against.

    Returns:
        A case whose ``expected`` values are ``expected``.

    """
    return EvalCase(id="q-1", inputs={"query": "q"}, expected=expected, metadata={})


async def _grade(
    name: str,
    case: EvalCase,
    output: EvalOutput,
    params: Mapping[str, str] | None = None,
    pass_score: float = 1.0,
) -> GradeResult:
    """Grade ``output`` with a ``code`` grader running the one check ``name``.

    Args:
        name: The check to run.
        case: The eval case.
        output: The output to grade.
        params: The check's parameters.
        pass_score: The check's own bar.

    Returns:
        The grader's verdict.

    """
    spec = CheckSpec(name=name, params=params or {}, pass_score=pass_score)
    grader = grader_from_config(GraderConfig(kind=GraderKind.CODE, checks=(spec,)))
    return await grader.grade(case, output)


def _answer(text: str, citations: tuple[str, ...] = ()) -> EvalOutput:
    """Return an output carrying ``text`` and ``citations``.

    Args:
        text: The answer text.
        citations: The cited source ids.

    Returns:
        An output carrying ``text`` and ``citations``.

    """
    return EvalOutput(answer=text, citations=citations, trace_id="t")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "score"),
    [("  The answer   is 42. ", 1.0), ("THE ANSWER IS 42.", 1.0), ("It is 41.", 0.0)],
)
async def test_exact_match_normalizes_case_and_whitespace(
    answer: str, score: float
) -> None:
    """Test that ``exact_match`` compares the normalized answer with the reference.

    **Why this test is important:**
      - The offline eval gate fails CI on this check; a normalization bug turns a correct
        answer into a regression, or a wrong one into a pass.

    **What it tests:**
      - Case and runs of whitespace are ignored, so both spellings of the reference score
        exactly 1.0 and pass; a different answer scores exactly 0.0 and fails.
      - The result is named after the check inside the ``code`` grader's rationale.

    Args:
        answer: The answer graded.
        score: Its expected score.

    """
    result = await _grade(
        CheckName.EXACT_MATCH,
        _case(reference_answer="the answer is 42."),
        _answer(answer),
    )
    assert result.score == pytest.approx(score)
    assert result.passed is (score > _HALF)
    assert result.grader == "code"
    assert result.rationale.startswith("exact_match=")


@pytest.mark.asyncio
async def test_citation_precision_recall_scores() -> None:
    """Test that citation precision and recall are the exact hand-computed fractions.

    **Why this test is important:**
      - Citation quality is a gated metric; an off-by-one in either ratio moves every
        verdict and is invisible behind a truthy assertion.

    **What it tests:**
      - Expected {a, d}, emitted a, b, c, a (the repeat counts once): precision is 1/3
        (one of three distinct ids is correct) and recall is 1/2 (one of two expected ids
        is cited).
      - With nothing expected and nothing cited, both score 1.0 (a correct abstention);
        with something expected and nothing cited, both score 0.0.
    """
    case = _case(expected_document_ids=json.dumps(["a", "d"]))
    cited = _answer("x", ("a", "b", "c", "a"))
    precision = await _grade(CheckName.CITATION_PRECISION, case, cited)
    recall = await _grade(CheckName.CITATION_RECALL, case, cited)
    assert precision.score == pytest.approx(1 / 3)
    assert recall.score == pytest.approx(0.5)
    abstain = _case(expected_document_ids="[]")
    for name in (CheckName.CITATION_PRECISION, CheckName.CITATION_RECALL):
        assert (await _grade(name, abstain, _answer("x"))).score == pytest.approx(1.0)
        assert (await _grade(name, case, _answer("x"))).score == pytest.approx(0.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "score"),
    [('{"total": 12.5}', 1.0), ('{"total": "12"}', 0.0), ("{}", 0.0), ("total: 12", 0.0)],
)
async def test_json_schema_grader(answer: str, score: float) -> None:
    """Test that ``json_schema`` passes only an answer that is JSON matching the schema.

    **Why this test is important:**
      - Structured-output steps are graded by this check; accepting a near miss (a string
        where a number is required) hides a broken extraction prompt.

    **What it tests:**
      - A conforming object scores 1.0; a wrong type, a missing required key and text that
        is not JSON each score 0.0.

    Args:
        answer: The answer graded.
        score: Its expected score.

    """
    result = await _grade(
        CheckName.JSON_SCHEMA, _case(), _answer(answer), params={"schema": _SCHEMA}
    )
    assert result.score == pytest.approx(score)


@pytest.mark.asyncio
async def test_regex_contains_graders() -> None:
    """Test ``regex`` and ``contains``, including a partial ``contains`` score.

    **Why this test is important:**
      - These checks gate formatting and required facts; ``contains`` must report the
        exact share found so a threshold below 1 means what it says.

    **What it tests:**
      - ``regex`` scores 1.0 when the pattern is found anywhere and 0.0 otherwise.
      - ``contains`` over three substrings with two present scores exactly 2/3: it fails
        at the default bar of 1.0 and passes at a bar of 0.6.
    """
    pattern = {"pattern": r"\bINV-\d{4}\b"}
    found = await _grade(CheckName.REGEX, _case(), _answer("see INV-2041"), pattern)
    missing = await _grade(CheckName.REGEX, _case(), _answer("see INV-20"), pattern)
    assert (found.score, missing.score) == (1.0, 0.0)
    needles = {"substrings": json.dumps(["PTO", "15 days", "accrual"])}
    text = _answer("PTO is 15 days a year.")
    strict = await _grade(CheckName.CONTAINS, _case(), text, needles)
    lenient = await _grade(CheckName.CONTAINS, _case(), text, needles, pass_score=0.6)
    assert strict.score == pytest.approx(2 / 3)
    assert (strict.passed, lenient.passed) == (False, True)


@pytest.mark.asyncio
async def test_rubric_is_a_keyword_and_length_proxy() -> None:
    """Test that ``rubric`` averages keyword coverage and the length bounds.

    **Why this test is important:**
      - The rubric is a cheap relevancy proxy; its score must be the documented mean of
        its criteria, not an opaque number.

    **What it tests:**
      - Keywords {refund, 30 days} with one present (0.5) and an answer within the length
        bounds (1.0) score exactly 0.75; the same answer over ``max_chars`` scores 0.25.
    """
    params = {"keywords": json.dumps(["refund", "30 days"]), "min_chars": "5"}
    within = await _grade(
        CheckName.RUBRIC,
        _case(),
        _answer("A refund is issued."),
        {**params, "max_chars": "40"},
    )
    over = await _grade(
        CheckName.RUBRIC,
        _case(),
        _answer("A refund is issued."),
        {**params, "max_chars": "6"},
    )
    assert within.score == pytest.approx(0.75)
    assert over.score == pytest.approx(0.25)


@pytest.mark.asyncio
async def test_code_grader_averages_checks_and_requires_each_to_pass() -> None:
    """Test that the ``code`` grader averages its checks and passes only if all pass.

    **Why this test is important:**
      - The gate reads one verdict per case; a mean that hides a failed required check
        would let a regression through.

    **What it tests:**
      - ``exact_match`` (1.0) and ``regex`` (0.0) together score 0.5 and fail.
      - The rationale names each check with its score.
    """
    checks = (
        CheckSpec(name=CheckName.EXACT_MATCH),
        CheckSpec(name=CheckName.REGEX, params={"pattern": r"\d{3}"}),
    )
    grader = grader_from_config(GraderConfig(kind=GraderKind.CODE, checks=checks))
    result = await grader.grade(_case(reference_answer="ok"), _answer("ok"))
    assert result.score == pytest.approx(_HALF)
    assert result.passed is False
    assert "exact_match=1" in result.rationale
    assert "regex=0" in result.rationale


@pytest.mark.parametrize(
    "checks",
    [
        (),
        (CheckSpec(name="levenshtein"),),
        (CheckSpec(name=CheckName.REGEX),),
        (CheckSpec(name=CheckName.REGEX, params={"pattern": "(unclosed"}),),
        (CheckSpec(name=CheckName.JSON_SCHEMA, params={"schema": "{not json"}),),
        (CheckSpec(name=CheckName.JSON_SCHEMA, params={"schema": '{"type": 7}'}),),
        (CheckSpec(name=CheckName.CONTAINS, params={"substrings": "[]"}),),
        (CheckSpec(name=CheckName.RUBRIC),),
        (CheckSpec(name=CheckName.RUBRIC, params={"min_chars": "many"}),),
    ],
)
def test_unknown_check_fails_loudly(checks: tuple[CheckSpec, ...]) -> None:
    """Test that a bad check list is refused when the grader is built, not mid-grade.

    **Why this test is important:**
      - A typo in config must stop the eval run at start with a coded error, never grade
        every case as a silent zero.

    **What it tests:**
      - No checks, an unknown check name, a regex with no or a malformed pattern, a schema
        that is not JSON or not a valid schema, an empty ``contains`` list, and a rubric
        with no criterion or a non-integer bound each raise ``INVALID_INPUT`` from
        ``grader_from_config``.

    Args:
        checks: The misconfigured check list.

    """
    with pytest.raises(AppError) as exc:
        _ = grader_from_config(GraderConfig(kind=GraderKind.CODE, checks=checks))
    assert exc.value.code is ErrorCode.INVALID_INPUT


def test_check_pass_score_outside_unit_interval_is_refused() -> None:
    """Test that a check's own bar must lie in ``[0, 1]``.

    **Why this test is important:**
      - A bar above 1 can never pass and one below 0 always passes; both are config bugs.

    **What it tests:**
      - ``CheckSpec(pass_score=1.5)`` raises ``INVALID_INPUT``.
    """
    with pytest.raises(AppError) as exc:
        _ = CheckSpec(name=CheckName.EXACT_MATCH, pass_score=1.5)
    assert exc.value.code is ErrorCode.INVALID_INPUT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "key"),
    [
        (CheckName.EXACT_MATCH, "reference_answer"),
        (CheckName.CITATION_PRECISION, "expected_document_ids"),
        (CheckName.CITATION_RECALL, "expected_document_ids"),
    ],
)
async def test_missing_reference_leaves_the_case_ungraded(name: str, key: str) -> None:
    """Test that a case missing the reference a check needs is left ungraded.

    **Why this test is important:**
      - A case with no reference cannot be graded; failing or scoring it 0 would blame
        the system for an eval set that simply lacks the reference.

    **What it tests:**
      - ``exact_match`` with no ``reference_answer`` and the citation checks with no
        ``expected_document_ids`` return ``graded=False`` (score 0, not passed) with a
        rationale naming the case and the key, and do not raise
      - the ``code`` grader over that one check is not graded either

    Args:
        name: The check run.
        key: The ``expected`` key the check reads.

    """
    result = await _grade(name, _case(), _answer("x"))

    assert (result.graded, result.passed, result.score) == (False, False, 0.0)
    assert "q-1" in result.rationale
    assert key in result.rationale


@pytest.mark.asyncio
async def test_malformed_citation_ids_are_still_invalid_input() -> None:
    """Test that ids that are present but not a JSON list are an eval-set error.

    **Why this test is important:**
      - A reference that is there but broken is a defect to fix, unlike an absent one,
        which only means the case is ungraded.

    **What it tests:**
      - ``citation_recall`` with ``expected_document_ids`` not a JSON list raises
        ``INVALID_INPUT``
    """
    with pytest.raises(AppError) as exc:
        _ = await _grade(
            CheckName.CITATION_RECALL,
            _case(expected_document_ids="not a list"),
            _answer("x"),
        )
    assert exc.value.code is ErrorCode.INVALID_INPUT


@pytest.mark.asyncio
async def test_code_grader_combines_only_graded_checks() -> None:
    """Test that an ungraded check is left out of the ``code`` mean and pass.

    **Why this test is important:**
      - A case with a reference answer but no expected documents must still be graded by
        the checks that can grade it, at their own score.

    **What it tests:**
      - ``exact_match`` (passes) with ``citation_recall`` (no ids: ungraded) gives the
        ``exact_match`` score 1.0, passed, graded, and the rationale says the recall was
        not graded
    """
    grader = code_grader_from_checks([
        CheckSpec(name=CheckName.EXACT_MATCH),
        CheckSpec(name=CheckName.CITATION_RECALL),
    ])

    result = await grader.grade(_case(reference_answer="ok"), _answer("ok"))

    assert (result.graded, result.passed, result.score) == (True, True, 1.0)
    assert "citation_recall: not graded" in result.rationale


@pytest.mark.asyncio
async def test_code_grader_is_hermetic(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that grading opens no socket or file and takes under a millisecond.

    **Why this test is important:**
      - CI gates on these graders; any I/O makes them flaky and any slowness makes the
        gate expensive.

    **What it tests:**
      - With ``socket.socket`` and ``open`` replaced by functions that fail the test, a
        grader running every check grades 200 times at a mean under 1 ms each.

    Args:
        monkeypatch: Replaces the socket and file openers.

    """
    checks = (
        CheckSpec(name=CheckName.EXACT_MATCH),
        CheckSpec(name=CheckName.REGEX, params={"pattern": "ok"}),
        CheckSpec(name=CheckName.CONTAINS, params={"substrings": '["ok"]'}),
        CheckSpec(name=CheckName.JSON_SCHEMA, params={"schema": '{"type": "string"}'}),
        CheckSpec(name=CheckName.CITATION_PRECISION),
        CheckSpec(name=CheckName.CITATION_RECALL),
        CheckSpec(name=CheckName.RUBRIC, params={"keywords": '["ok"]'}),
    )
    grader = grader_from_config(GraderConfig(kind=GraderKind.CODE, checks=checks))
    case = _case(reference_answer='"ok"', expected_document_ids='["a"]')
    output = _answer('"ok"', ("a",))

    def _no_io(*_args: object, **_kwargs: object) -> None:
        """Fail the test on any I/O attempt.

        Args:
            *_args: Ignored.
            **_kwargs: Ignored.

        """
        pytest.fail("a code grader performed I/O")

    monkeypatch.setattr(socket, "socket", _no_io)
    monkeypatch.setattr(builtins, "open", _no_io)
    runs = 200
    start = time.perf_counter()
    results = [await grader.grade(case, output) for _ in range(runs)]
    elapsed = (time.perf_counter() - start) / runs
    assert all(r.passed for r in results)
    assert elapsed < _MAX_GRADE_SECONDS
