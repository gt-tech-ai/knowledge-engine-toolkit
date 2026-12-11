"""A decorator that grades a case expecting abstention as an abstention.

A case whose ``expected`` sets ``abstain`` to ``"true"`` asks the system to decline: the
right answer cites nothing. Graders that look for a citation marker or compare against a
reference answer score that correctly declined answer low (a composite of a citation
regex and a judge capped it at 0.5), so ``AbstentionGrader`` decides such a case itself:
nothing cited passes at 1.0, any citation fails at 0.0. Every other case goes to the
wrapped grader unchanged. Wrap the configured grader at the composition root.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from techai_webutils.core.interfaces.grader import Grader, GradeResult

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.dataset import EvalCase
    from techai_webutils.core.interfaces.grader import EvalOutput

EXPECTED_ABSTAIN_KEY = "abstain"
"""The ``EvalCase.expected`` key that marks a case expecting abstention (``"true"``)."""


class AbstentionGrader(Grader):
    """Grades a case expecting abstention by whether the answer cites nothing."""

    def __init__(self, inner: Grader, *, name: str) -> None:
        """Wrap ``inner``.

        Args:
            inner: Grades every case that does not expect abstention.
            name: The grader name an abstention verdict carries, the wrapped grader's
                (its kind), so a report keys both kinds of case alike.

        """
        self._inner: Grader = inner
        self._name: str = name

    @override
    async def grade(self, case: EvalCase, output: EvalOutput) -> GradeResult:
        """Return the abstention verdict for a case expecting one, else ``inner``'s.

        Args:
            case: The eval case the output answers.
            output: What the system under test produced for ``case``.

        Returns:
            For a case expecting abstention, a pass at 1.0 when nothing is cited and a
            fail at 0.0 otherwise; for any other case, the wrapped grader's verdict.

        """
        if case.expected.get(EXPECTED_ABSTAIN_KEY, "").strip().lower() != "true":
            return await self._inner.grade(case, output)
        if not output.citations:
            return GradeResult(
                grader=self._name,
                score=1.0,
                passed=True,
                rationale="expected abstention: nothing cited",
            )
        return GradeResult(
            grader=self._name,
            score=0.0,
            passed=False,
            rationale=f"expected abstention, cited {len(set(output.citations))}",
        )
