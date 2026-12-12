"""The ``code`` grader: runs a fixed list of deterministic checks over one output.

Each check scores and passes against its own bar; the grader's score is their mean, and it
passes only when every check passes, so a required check is never averaged away.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, final, override

from techai_webutils.clients.grader.code.checks import CHECKS, CheckSpec
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.grader import Grader, GradeResult

if TYPE_CHECKING:
    from collections.abc import Sequence

    from techai_webutils.clients.grader.code.checks import ScoreFn
    from techai_webutils.core.interfaces.dataset import EvalCase
    from techai_webutils.core.interfaces.grader import EvalOutput


@final
class Check(Grader):
    """One built check, a ``Grader`` named after it (``exact_match``, ``regex``, …)."""

    def __init__(self, spec: CheckSpec) -> None:
        """Build the check ``spec`` names, validating its parameters now.

        Args:
            spec: The check's name, parameters and bar.

        Raises:
            AppError: ``INVALID_INPUT`` for an unknown check or a bad parameter.

        """
        build = CHECKS.get(spec.name)
        if build is None:
            raise AppError(ErrorCode.INVALID_INPUT, f"unknown code check: {spec.name!r}")
        self._name = spec.name
        self._score: ScoreFn = build(spec)
        self._pass = spec.pass_score

    @override
    async def grade(self, case: EvalCase, output: EvalOutput) -> GradeResult:
        """Return the check's verdict on ``output`` for ``case``.

        Args:
            case: The eval case.
            output: What the system produced.

        Returns:
            The check's score, pass/fail against its own bar, and rationale.

        """
        score, rationale = self._score(case, output)
        if score is None:
            return GradeResult.abstain(self._name, rationale)
        return GradeResult(self._name, score, score >= self._pass, rationale)


@final
class CodeGrader(Grader):
    """Runs every check over an output; named ``code``."""

    def __init__(self, checks: Sequence[Grader]) -> None:
        """Bind the checks to run, in order.

        Args:
            checks: The checks, at least one.

        Raises:
            AppError: ``INVALID_INPUT`` when ``checks`` is empty.

        """
        if not checks:
            raise AppError(
                ErrorCode.INVALID_INPUT, "code grader needs at least one check"
            )
        self._checks = tuple(checks)

    @override
    async def grade(self, case: EvalCase, output: EvalOutput) -> GradeResult:
        """Return the mean of the graded checks' scores; pass only when each passes.

        A check that left the case ungraded is left out of the mean and the pass; when
        every check did, so does the grader.

        Args:
            case: The eval case.
            output: What the system produced.

        Returns:
            The ``code`` verdict, its rationale naming each check's score; not graded
            when no check graded the case.

        """
        results = [await check.grade(case, output) for check in self._checks]
        graded = [r for r in results if r.graded]
        if not graded:
            reasons = "; ".join(f"{r.grader}: {r.rationale}" for r in results)
            return GradeResult.abstain("code", reasons)
        score = sum(r.score for r in graded) / len(graded)
        rationale = "; ".join(
            f"{r.grader}={r.score:.3g}: {r.rationale}"
            if r.graded
            else f"{r.grader}: not graded ({r.rationale})"
            for r in results
        )
        return GradeResult("code", score, all(r.passed for r in graded), rationale)


def code_grader_from_checks(specs: Sequence[CheckSpec]) -> CodeGrader:
    """Build a ``CodeGrader`` running the checks ``specs`` name.

    No checks, an unknown check or a bad parameter is ``INVALID_INPUT``, raised by
    ``Check`` and ``CodeGrader``.

    Args:
        specs: The configured checks, at least one.

    Returns:
        The grader.

    """
    return CodeGrader([Check(spec) for spec in specs])
