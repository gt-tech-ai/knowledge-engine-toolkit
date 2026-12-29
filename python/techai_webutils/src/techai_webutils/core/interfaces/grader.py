"""``Grader`` — scores one system output against one eval case.

Graders are the unit an ``Evaluator`` aggregates; ``EvalOutput`` is what they grade. The
backends are ``clients/grader`` kinds (``stub``, ``parse``, ``ranking``, ``code``,
``llm_judge``, ``composite``), selected by ``grader_from_config``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.dataset import EvalCase


@dataclass(frozen=True, slots=True)
class EvalSource:
    """One source an answer was generated from, with its text."""

    id: str
    """The source's id (a chunk or document id, as the producer names it)."""
    text: str
    """The text the answer was generated from."""


@dataclass(frozen=True, slots=True)
class EvalOutput:
    """What the system under test produced for one case."""

    answer: str
    """The generated answer text."""
    citations: tuple[str, ...]
    """Ids of the sources the answer cites, in order."""
    trace_id: str
    """The OTel trace id of the run (links a result to its trace)."""
    retrieved: tuple[str, ...] = ()
    """Ids of the documents retrieval ranked for the case, best first (ranking
    graders)."""
    sources: tuple[EvalSource, ...] = ()
    """The sources the answer was generated from, in order, with their text; empty when
    the producer supplies none. A grounded judge reads them."""


@dataclass(frozen=True, slots=True)
class GradeResult:
    """One grader's verdict on one output."""

    grader: str
    """The grader's name (keys ``EvalReport.per_grader``)."""
    score: float
    """The score in ``[0.0, 1.0]``."""
    passed: bool
    """Whether the output met this grader's bar."""
    rationale: str
    """Why the grader scored it so (human-readable)."""
    components: tuple[GradeResult, ...] = ()
    """The child verdicts a ``composite`` grader combined, in config order; empty for
    every other kind."""
    graded: bool = True
    """``False`` when the grader could not grade the case (it lacks the reference the
    grader needs): the case is left out of rates and means instead of scoring 0."""
    aspect: str = ""
    """The aspect a composite labelled this verdict with, from its config; empty
    outside a composite's ``components``. ``grader`` keeps naming the grader kind, so two
    children of one kind are told apart by their aspect."""

    @classmethod
    def abstain(cls, grader: str, rationale: str) -> GradeResult:
        """Return the verdict of a grader that could not grade the case.

        The score is 0.0 and the grade does not pass, but ``graded`` is ``False``, so
        aggregators skip it. It is a different thing from a system abstaining (see
        ``clients/grader/abstention``): here the grader abstains, not the answer.

        Args:
            grader: The grader's name.
            rationale: Why it could not grade (names the missing reference).

        Returns:
            A not-graded verdict.

        """
        return cls(grader, 0.0, passed=False, rationale=rationale, graded=False)


class Grader(ABC):
    """Scores a system output for an eval case."""

    @abstractmethod
    async def grade(self, case: EvalCase, output: EvalOutput) -> GradeResult:
        """Return this grader's verdict on ``output`` for ``case``.

        Args:
            case: The eval case the output answers.
            output: What the system under test produced for ``case``.

        Returns:
            This grader's score, pass/fail and rationale.

        """
