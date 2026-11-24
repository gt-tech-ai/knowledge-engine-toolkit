"""The ``composite`` grader: combines child graders' verdicts on one output.

The children run concurrently. The score is ``Σ wᵢ·sᵢ / Σ wᵢ`` over the children's
scores, with equal weights when none are configured. The output passes when every
required child passes (every child when none is marked required). The rationale names
each failing child by its aspect. A child that raises does not abort the others: it
becomes a failing component scored 0, ``grader error: <code>``, and is logged once.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, final, override

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.grader import Grader, GradeResult

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from techai_webutils.core.interfaces.dataset import EvalCase
    from techai_webutils.core.interfaces.grader import EvalOutput

logger = logging.getLogger(__name__)

NAME = "composite"
"""The composite grader's name in ``GradeResult.grader``."""


@final
class CompositeGrader(Grader):
    """Grades an output with every child and combines their verdicts."""

    def __init__(
        self,
        children: Sequence[tuple[str, Grader]],
        weights: Mapping[str, float],
        required: frozenset[str],
    ) -> None:
        """Bind the labelled children, their weights and the required aspects.

        The builder validates the shape (``GraderConfig.__post_init__``): unique aspects,
        weights covering every child with a positive sum, required aspects that exist.

        Args:
            children: ``(aspect, grader)`` pairs, in config order.
            weights: Each aspect's weight; empty weighs every child equally.
            required: The aspects that must pass; empty requires every child.

        """
        self._children = tuple(children)
        self._weights = {
            aspect: weights[aspect] if weights else 1.0 for aspect, _ in children
        }
        self._required = required or frozenset(aspect for aspect, _ in children)

    @override
    async def grade(self, case: EvalCase, output: EvalOutput) -> GradeResult:
        """Grade ``output`` with every child and combine the verdicts.

        Args:
            case: The eval case the output answers.
            output: What the system under test produced for ``case``.

        Returns:
            The weighted score, the AND of the required children, the failing children's
            rationales, and each child's verdict in ``components``.

        """
        outcomes = await asyncio.gather(
            *(grader.grade(case, output) for _, grader in self._children),
            return_exceptions=True,
        )
        results = [
            _contained(aspect, outcome)
            for (aspect, _), outcome in zip(self._children, outcomes, strict=True)
        ]
        labelled = list(
            zip((aspect for aspect, _ in self._children), results, strict=True)
        )
        total = sum(self._weights.values())
        score = sum(self._weights[aspect] * r.score for aspect, r in labelled) / total
        passed = all(r.passed for aspect, r in labelled if aspect in self._required)
        failing = [f"{aspect}: {r.rationale}" for aspect, r in labelled if not r.passed]
        return GradeResult(
            NAME,
            score,
            passed=passed,
            rationale="; ".join(failing) or "every component passed",
            components=tuple(results),
        )


def _contained(aspect: str, outcome: GradeResult | BaseException) -> GradeResult:
    """Return a child's verdict, turning a raised exception into a failing one.

    A non-``Exception`` the child raised (cancellation, interpreter exit) is re-raised.

    Args:
        aspect: The child's aspect, naming a failing verdict.
        outcome: The child's verdict, or what it raised.

    Returns:
        The child's verdict, or a zero-scored failing verdict naming the error code.

    """
    if isinstance(outcome, GradeResult):
        return outcome
    if not isinstance(outcome, Exception):
        raise outcome
    code = outcome.code if isinstance(outcome, AppError) else ErrorCode.INTERNAL
    logger.warning(
        "composite grader child failed",
        extra={"aspect": aspect, "error_code": str(code)},
        exc_info=outcome,
    )
    return GradeResult(aspect, 0.0, passed=False, rationale=f"grader error: {code}")
