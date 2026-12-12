"""The ``code`` grader's checks: deterministic scores of an answer, no I/O, no model.

Each check is built once from a ``CheckSpec`` into a pure scoring function
``(case, output) -> (score, rationale)``; a bad name or parameter fails then, with
``INVALID_INPUT``, never while grading. Parameters are strings, as config data is; list
parameters are JSON lists of strings, like an eval case's list references.

- ``exact_match``: the answer equals ``expected["reference_answer"]`` after case folding
  and whitespace collapsing (1 or 0).
- ``regex``: ``params["pattern"]`` is found in the answer (1 or 0).
- ``contains``: the share of ``params["substrings"]`` found in the answer.
- ``json_schema``: the answer is JSON valid against ``params["schema"]`` (1 or 0). Needs
  the ``grader-code`` extra (``jsonschema``), imported when the check is built.
- ``citation_precision`` / ``citation_recall``: the cited ids (each counted once) against
  ``expected["expected_document_ids"]``: correct over cited, and correct over expected. A
  case expecting nothing scores 1 when nothing is cited.
- A check that reads an ``expected`` key (``exact_match``, ``citation_*``) on a case that
  lacks it scores ``None``: the case is not graded by that check (``GradeResult.graded``
  is ``False``), neither failed nor scored 0.
- ``rubric``: a **proxy**, not a semantic judge (that is the ``llm_judge`` grader): the
  mean of keyword coverage (``params["keywords"]``, case-folded) and whether the answer's
  length lies within ``params["min_chars"]`` / ``params["max_chars"]``.
"""

from __future__ import annotations

import importlib
import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, cast

from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from techai_webutils.core.interfaces.dataset import EvalCase
    from techai_webutils.core.interfaces.grader import EvalOutput

    Score = tuple[float | None, str]
    """A check's score in ``[0, 1]`` (``None``: the case cannot be graded by this check)
    and its terse rationale."""
    ScoreFn = Callable[[EvalCase, EvalOutput], Score]
    """A built check: a pure function of the case and the output."""

EXPECTED_REFERENCE_KEY = "reference_answer"
"""The eval case's ``expected`` key holding the reference answer (``exact_match``)."""
EXPECTED_DOCUMENT_IDS_KEY = "expected_document_ids"
"""The eval case's ``expected`` key holding the ids an answer should cite, as a JSON
list."""


class CheckName(StrEnum):
    """The checks a ``code`` grader can run."""

    EXACT_MATCH = "exact_match"
    """The normalized answer equals the reference answer."""
    REGEX = "regex"
    """A configured pattern is found in the answer."""
    CONTAINS = "contains"
    """The share of configured substrings found in the answer."""
    JSON_SCHEMA = "json_schema"
    """The answer is JSON valid against a configured schema."""
    CITATION_PRECISION = "citation_precision"
    """Correct cited ids over cited ids."""
    CITATION_RECALL = "citation_recall"
    """Correct cited ids over expected ids."""
    RUBRIC = "rubric"
    """A keyword and length heuristic (a proxy for relevancy)."""


@dataclass(frozen=True, slots=True)
class CheckSpec:
    """One configured check of a ``code`` grader."""

    name: str
    """A ``CheckName`` value."""
    params: Mapping[str, str] = field(default_factory=dict[str, str])
    """The check's parameters (``pattern``, ``substrings``, ``schema``, ``keywords``,
    ``min_chars``, ``max_chars``); unused keys are ignored."""
    pass_score: float = 1.0
    """The score in ``[0, 1]`` this check must reach to pass."""

    def __post_init__(self) -> None:
        """Reject a pass score outside ``[0, 1]`` (``INVALID_INPUT``).

        Raises:
            AppError: Check pass_score ``self.pass_score`` is outside [0, 1].

        """
        if not 0.0 <= self.pass_score <= 1.0:
            msg = f"check pass_score {self.pass_score} is outside [0, 1]"
            raise AppError(ErrorCode.INVALID_INPUT, msg)


def _normalize(text: str) -> str:
    """Return ``text`` case-folded with runs of whitespace collapsed to one space.

    Args:
        text: The text.

    Returns:
        ``text`` case-folded with runs of whitespace collapsed to one space.

    """
    return " ".join(text.casefold().split())


def _strings(text: str, what: str) -> list[str]:
    """Parse ``text`` as a JSON list of strings.

    Args:
        text: The JSON text.
        what: What the list is, for the error message.

    Returns:
        The strings.

    Raises:
        AppError: ``INVALID_INPUT`` when ``text`` is not a JSON list of strings.

    """
    try:
        value = cast("object", json.loads(text))
    except ValueError as exc:
        raise AppError(ErrorCode.INVALID_INPUT, f"{what} is not JSON") from exc
    items = cast("list[object]", value) if isinstance(value, list) else None
    strings = [v for v in items or [] if isinstance(v, str)]
    if items is None or len(strings) != len(items):
        raise AppError(ErrorCode.INVALID_INPUT, f"{what} must be a JSON list of strings")
    return strings


def _expected(case: EvalCase, key: str) -> str | None:
    """Return the case's ``expected[key]``, or ``None`` when the case has none.

    Args:
        case: The eval case.
        key: The reference key.

    Returns:
        The reference value, or ``None``.

    """
    return case.expected.get(key)


def _missing(case: EvalCase, key: str) -> Score:
    """Return the not-graded score of a case that lacks the reference ``key``.

    The eval set simply carries no reference for this case, which is not the answer's
    fault: the check leaves the case ungraded instead of scoring or failing it.

    Args:
        case: The eval case.
        key: The reference key it lacks.

    Returns:
        ``None`` and a rationale naming the case and the key.

    """
    return None, f"eval case {case.id!r} has no expected {key!r}"


def _required(spec: CheckSpec, key: str) -> str:
    """Return the check's required parameter ``key``.

    Args:
        spec: The check.
        key: The parameter name.

    Returns:
        The parameter's value.

    Raises:
        AppError: ``INVALID_INPUT`` when the parameter is missing or empty.

    """
    value = spec.params.get(key, "")
    if not value:
        raise AppError(ErrorCode.INVALID_INPUT, f"{spec.name} check requires {key!r}")
    return value


def _exact_match(_spec: CheckSpec) -> ScoreFn:
    """Build ``exact_match``.

    Args:
        _spec: The check (no parameters).

    Returns:
        The scoring function.

    """

    def score(case: EvalCase, output: EvalOutput) -> Score:
        """Score 1 when the normalized answer equals the normalized reference.

        Args:
            case: The eval case.
            output: The output.

        Returns:
            The score and rationale.

        """
        reference = _expected(case, EXPECTED_REFERENCE_KEY)
        if reference is None:
            return _missing(case, EXPECTED_REFERENCE_KEY)
        equal = _normalize(output.answer) == _normalize(reference)
        return (
            (1.0, "matches the reference")
            if equal
            else (0.0, "differs from the reference")
        )

    return score


def _regex(spec: CheckSpec) -> ScoreFn:
    """Build ``regex``, compiling its pattern now.

    Args:
        spec: The check, with ``pattern``.

    Returns:
        The scoring function.

    Raises:
        AppError: ``INVALID_INPUT`` for a missing or malformed pattern.

    """
    source = _required(spec, "pattern")
    try:
        pattern = re.compile(source)
    except re.error as exc:
        msg = f"regex check pattern {source!r} is invalid: {exc}"
        raise AppError(ErrorCode.INVALID_INPUT, msg) from exc

    def score(_case: EvalCase, output: EvalOutput) -> Score:
        """Score 1 when the pattern is found in the answer.

        Args:
            _case: The eval case (unused).
            output: The output.

        Returns:
            The score and rationale.

        """
        if pattern.search(output.answer):
            return 1.0, f"found {source!r}"
        return 0.0, f"no match for {source!r}"

    return score


def _contains(spec: CheckSpec) -> ScoreFn:
    """Build ``contains``.

    Args:
        spec: The check, with ``substrings``.

    Returns:
        The scoring function.

    Raises:
        AppError: ``INVALID_INPUT`` for a missing or empty substring list.

    """
    needles = _strings(_required(spec, "substrings"), "contains check substrings")
    if not needles:
        raise AppError(ErrorCode.INVALID_INPUT, "contains check needs a substring")

    def score(_case: EvalCase, output: EvalOutput) -> Score:
        """Score the share of substrings found in the answer.

        Args:
            _case: The eval case (unused).
            output: The output.

        Returns:
            The score and rationale.

        """
        missing = [n for n in needles if n not in output.answer]
        found = len(needles) - len(missing)
        return found / len(needles), f"missing {missing}" if missing else "all present"

    return score


def _json_schema(spec: CheckSpec) -> ScoreFn:
    """Build ``json_schema``, importing its ``jsonschema`` backend now.

    Args:
        spec: The check, with ``schema``.

    Returns:
        The scoring function.

    Raises:
        AppError: ``INVALID_INPUT`` when the ``grader-code`` extra is not installed (a
            missing or invalid schema is refused by the backend).

    """
    text = _required(spec, "schema")
    try:
        backend = importlib.import_module("techai_webutils.clients.grader.code.schema")
    except ImportError as exc:
        msg = "json_schema check requires techai-webutils[grader-code]"
        raise AppError(ErrorCode.INVALID_INPUT, msg) from exc
    build = cast("Callable[[str], ScoreFn]", backend.json_schema_check)
    return build(text)


def _citations(case: EvalCase, output: EvalOutput) -> tuple[set[str], set[str]] | None:
    """Return the distinct cited ids and the expected ids.

    Args:
        case: The eval case.
        output: The output.

    Returns:
        The distinct cited ids and the expected ids, or ``None`` when the case expects
        no document ids.

    """
    raw = _expected(case, EXPECTED_DOCUMENT_IDS_KEY)
    if raw is None:
        return None
    expected = _strings(raw, f"eval case {case.id!r} {EXPECTED_DOCUMENT_IDS_KEY}")
    return set(output.citations), set(expected)


def _ratio(correct: int, total: int, what: str) -> Score:
    """Return ``correct / total`` with its rationale; ``total == 0`` scores 1.

    Args:
        correct: The numerator.
        total: The denominator.
        what: What the denominator counts.

    Returns:
        The score and rationale.

    """
    if total == 0:
        return 1.0, f"no {what}"
    return correct / total, f"{correct}/{total} {what} correct"


def _citation_precision(_spec: CheckSpec) -> ScoreFn:
    """Build ``citation_precision``.

    Args:
        _spec: The check (no parameters).

    Returns:
        The scoring function.

    """

    def score(case: EvalCase, output: EvalOutput) -> Score:
        """Score correct cited ids over cited ids.

        Nothing cited scores 1 only when nothing is expected.

        Args:
            case: The eval case.
            output: The output.

        Returns:
            The score and rationale.

        """
        ids = _citations(case, output)
        if ids is None:
            return _missing(case, EXPECTED_DOCUMENT_IDS_KEY)
        cited, expected = ids
        if not cited and expected:
            return 0.0, "nothing cited"
        return _ratio(len(cited & expected), len(cited), "cited")

    return score


def _citation_recall(_spec: CheckSpec) -> ScoreFn:
    """Build ``citation_recall``.

    Args:
        _spec: The check (no parameters).

    Returns:
        The scoring function.

    """

    def score(case: EvalCase, output: EvalOutput) -> Score:
        """Score correct cited ids over expected ids.

        Args:
            case: The eval case.
            output: The output.

        Returns:
            The score and rationale.

        """
        ids = _citations(case, output)
        if ids is None:
            return _missing(case, EXPECTED_DOCUMENT_IDS_KEY)
        cited, expected = ids
        return _ratio(len(cited & expected), len(expected), "expected")

    return score


def _bound(spec: CheckSpec, key: str) -> int | None:
    """Return the rubric's optional integer length bound ``key``.

    Args:
        spec: The check.
        key: ``min_chars`` or ``max_chars``.

    Returns:
        The bound, or ``None`` when unset.

    Raises:
        AppError: ``INVALID_INPUT`` when the bound is not an integer.

    """
    value = spec.params.get(key, "")
    if not value:
        return None
    try:
        return int(value)
    except ValueError as exc:
        msg = f"rubric check {key} {value!r} is not an integer"
        raise AppError(ErrorCode.INVALID_INPUT, msg) from exc


def _rubric(spec: CheckSpec) -> ScoreFn:
    """Build ``rubric``.

    Args:
        spec: The check, with ``keywords`` and/or ``min_chars`` / ``max_chars``.

    Returns:
        The scoring function.

    Raises:
        AppError: ``INVALID_INPUT`` when no criterion is configured or a bound is not an
            integer.

    """
    raw = spec.params.get("keywords", "")
    keywords = (
        [_normalize(k) for k in _strings(raw, "rubric check keywords")] if raw else []
    )
    low, high = _bound(spec, "min_chars"), _bound(spec, "max_chars")
    if not keywords and low is None and high is None:
        msg = "rubric check needs keywords, min_chars or max_chars"
        raise AppError(ErrorCode.INVALID_INPUT, msg)

    def score(_case: EvalCase, output: EvalOutput) -> Score:
        """Score the mean of keyword coverage and the length criterion.

        Args:
            _case: The eval case (unused).
            output: The output.

        Returns:
            The score and rationale.

        """
        parts: list[float] = []
        if keywords:
            answer = _normalize(output.answer)
            parts.append(sum(k in answer for k in keywords) / len(keywords))
        if low is not None or high is not None:
            size = len(output.answer)
            within = (low is None or size >= low) and (high is None or size <= high)
            parts.append(1.0 if within else 0.0)
        return sum(parts) / len(parts), f"criteria {parts}"

    return score


CHECKS: Mapping[str, Callable[[CheckSpec], ScoreFn]] = {
    CheckName.EXACT_MATCH: _exact_match,
    CheckName.REGEX: _regex,
    CheckName.CONTAINS: _contains,
    CheckName.JSON_SCHEMA: _json_schema,
    CheckName.CITATION_PRECISION: _citation_precision,
    CheckName.CITATION_RECALL: _citation_recall,
    CheckName.RUBRIC: _rubric,
}
"""Each check's builder, keyed by ``CheckName``."""
