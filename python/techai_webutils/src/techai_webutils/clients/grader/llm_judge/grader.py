"""The ``llm_judge`` grader: scores an answer with an injected judge ``LLMProvider``.

The grader is a consumer of the ``LLMProvider`` seam, never a new model client: the eval
composition root builds the judge model (``GraderConfig.judge_llm``, a cheaper model than
the answering one) with its decorators and injects it. It runs in eval context only,
never on the request path. It never raises into the eval run.

A coded failure of the judge call, or a reply ``JudgePrompt`` cannot parse (a refusal, a
score outside ``[0, 1]``), fails that one grade under the reference rubric (score 0, the
code and the raw reply in the rationale). Under a rubric that needs sources (the grounded
one) it leaves the case ungraded instead, with the same rationale, and logs a warning
``llm judge could not grade`` with the ``error_code``: the judge did not judge the
answer, so the answer is not counted as failing. A case the rubric cannot grade (no
reference for the reference rubric, no sources for the grounded one) is left ungraded
without a model call.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, final, override

from techai_webutils.clients.grader.llm_judge.prompt import REFERENCE_KEY
from techai_webutils.core.errors import AppError
from techai_webutils.core.interfaces.grader import Grader, GradeResult
from techai_webutils.core.interfaces.llm import LLMConfig

if TYPE_CHECKING:
    from techai_webutils.clients.grader.llm_judge.prompt import JudgePrompt
    from techai_webutils.core.interfaces.dataset import EvalCase
    from techai_webutils.core.interfaces.grader import EvalOutput
    from techai_webutils.core.interfaces.llm import LLMProvider

NAME = "llm_judge"
"""The grader's name (keys ``EvalReport.per_grader``)."""
_VERDICT_TOKENS = 256
"""The judge's token limit: room for one short JSON verdict."""

logger = logging.getLogger(__name__)


def _failed(error: AppError, detail: str) -> GradeResult:
    """Return the failing grade for a judge that could not score.

    Args:
        error: The coded error.
        detail: What to show beside the code (the error or the raw reply).

    Returns:
        A grade of 0 that does not pass, naming the code.

    """
    rationale = f"judge failed ({error.code}): {detail}"
    return GradeResult(NAME, 0.0, passed=False, rationale=rationale)


@final
class LlmJudgeGrader(Grader):
    """Grades with a judge model and a rubric prompt; named ``llm_judge``."""

    def __init__(self, llm: LLMProvider, prompt: JudgePrompt, pass_score: float) -> None:
        """Bind the judge model, the rubric and the bar.

        Args:
            llm: The judge model, decorated at the composition root.
            prompt: The rubric and reply format.
            pass_score: The bar in ``[0, 1]``; a judged score at or above it passes.

        """
        self._llm = llm
        self._prompt = prompt
        self._pass = pass_score

    @override
    async def grade(self, case: EvalCase, output: EvalOutput) -> GradeResult:
        """Return the judge's verdict on ``output`` for ``case``.

        Args:
            case: The eval case.
            output: What the system produced.

        Returns:
            The judged score, pass/fail against the bar and the judge's reason. When the
            call fails with a coded error or the reply cannot be parsed: a failing grade,
            or a not-graded verdict when the rubric needs sources. A not-graded verdict,
            without calling the model, when the rubric needs a reference the case lacks
            or sources the output lacks.

        """
        missing = self._missing(case, output)
        if missing:
            return GradeResult.abstain(NAME, missing)
        messages = self._prompt.render(case, output)
        try:
            call = LLMConfig(temperature=0.0, max_tokens=_VERDICT_TOKENS)
            reply = await self._llm.complete(messages, call)
        except AppError as exc:
            return self._unjudged(exc, exc.message)
        try:
            score, reason = self._prompt.parse(reply.content)
        except AppError as exc:
            return self._unjudged(exc, f"{exc.message}: {reply.content}")
        return GradeResult(NAME, score, passed=score >= self._pass, rationale=reason)

    def _missing(self, case: EvalCase, output: EvalOutput) -> str:
        """Return what the rubric needs that the case or output lacks, or ``""``.

        Args:
            case: The eval case.
            output: What the system produced.

        Returns:
            Why the case cannot be graded, or ``""`` when it can.

        """
        if self._prompt.needs_reference and REFERENCE_KEY not in case.expected:
            return f"eval case {case.id!r} has no expected {REFERENCE_KEY!r}"
        if self._prompt.needs_sources and not output.sources:
            return "the output carries no sources to judge against"
        return ""

    def _unjudged(self, error: AppError, detail: str) -> GradeResult:
        """Return the verdict when the judge could not score the answer.

        Args:
            error: The coded error.
            detail: What to show beside the code (the error or the raw reply).

        Returns:
            A not-graded verdict under a rubric that needs sources (logged once at
            warning), else a failing grade. The not-graded rationale names the code
            only: the provider's message or the raw reply can echo the sources, which
            are tenant text, and the rationale is stored.

        """
        if not self._prompt.needs_sources:
            return _failed(error, detail)
        logger.warning("llm judge could not grade", extra={"error_code": str(error.code)})
        return GradeResult.abstain(NAME, f"judge failed ({error.code})")
