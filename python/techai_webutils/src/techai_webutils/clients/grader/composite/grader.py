"""The ``composite`` grader: combines child graders' verdicts on one output.

The children run concurrently. The score is ``Σ wᵢ·sᵢ / Σ wᵢ`` over the children's
scores, with equal weights when none are configured. The output passes when every
required child passes (every child when none is marked required). The rationale names
each failing child by its aspect. A child that raises does not abort the others: it
becomes a failing component scored 0, ``grader error: <code>``, and is logged once.

Each component carries its child's aspect (``GradeResult.aspect``), on every path: a
child that raises, one that leaves the case ungraded, and a nested composite, which is
labelled by the outer aspect and labels its own children in turn.

A child that leaves the case ungraded (``GradeResult.graded`` is ``False``) is left out:
the weights renormalize over the graded children, only a graded required child must pass,
and the rationale names the ungraded aspects. When every child is ungraded so is the
composite.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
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
            The weighted score over the graded children (their plain mean when every
            graded child weighs 0), the AND of the graded required
            children, the failing and ungraded children's rationales, and each child's
            verdict in ``components``, labelled with its aspect; not graded when no
            child graded the case.

        """
        results = list(
            await asyncio.gather(
                *(
                    _contained(aspect, grader, case, output)
                    for aspect, grader in self._children
                )
            )
        )
        labelled = [
            (aspect, replace(r, aspect=aspect))
            for aspect, r in zip(
                (aspect for aspect, _ in self._children), results, strict=True
            )
        ]
        components = tuple(r for _, r in labelled)
        ungraded = [f"{aspect}: {r.rationale}" for aspect, r in labelled if not r.graded]
        graded = [(aspect, r) for aspect, r in labelled if r.graded]
        if not graded:
            return GradeResult(
                NAME,
                0.0,
                passed=False,
                rationale="; ".join(ungraded),
                components=components,
                graded=False,
            )
        weights = {aspect: self._weights[aspect] for aspect, _ in graded}
        if not sum(weights.values()):
            # Only zero-weight children graded: their plain mean, never a 0/0.
            weights = dict.fromkeys(weights, 1.0)
        total = sum(weights.values())
        score = sum(weights[aspect] * r.score for aspect, r in graded) / total
        passed = all(r.passed for aspect, r in graded if aspect in self._required)
        failing = [f"{aspect}: {r.rationale}" for aspect, r in graded if not r.passed]
        notes = [f"ungraded {u}" for u in ungraded]
        return GradeResult(
            NAME,
            score,
            passed=passed,
            rationale="; ".join([*failing, *notes]) or "every component passed",
            components=components,
        )


async def _contained(
    aspect: str, grader: Grader, case: EvalCase, output: EvalOutput
) -> GradeResult:
    """Return a child's verdict, turning an error it raises into a failing one.

    A non-``Exception`` the child raises (cancellation, interpreter exit) propagates.

    Args:
        aspect: The child's aspect, naming a failing verdict.
        grader: The child grader.
        case: The eval case the output answers.
        output: What the system under test produced for ``case``.

    Returns:
        The child's verdict, or a zero-scored failing verdict naming the error code.

    """
    try:
        result = await grader.grade(case, output)
    except Exception as exc:
        code = exc.code if isinstance(exc, AppError) else ErrorCode.INTERNAL
        logger.warning(
            "composite grader child failed",
            extra={"aspect": aspect, "error_code": str(code)},
            exc_info=True,
        )
        return GradeResult(aspect, 0.0, passed=False, rationale=f"grader error: {code}")
    return result
