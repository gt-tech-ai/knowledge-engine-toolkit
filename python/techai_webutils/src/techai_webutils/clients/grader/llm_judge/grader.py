"""The ``llm_judge`` grader: scores an answer with an injected judge ``LLMProvider``.

The grader is a consumer of the ``LLMProvider`` seam, never a new model client: the eval
composition root builds the judge model (``GraderConfig.judge_llm``, a cheaper model than
the answering one) with its decorators and injects it. It runs in eval context only,
never on the request path. A coded failure of the judge call, or a reply ``JudgePrompt``
cannot parse, fails that one grade (score 0, the code and the raw reply in the
rationale); it never raises into the eval run.
"""

from __future__ import annotations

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
            The judged score, pass/fail against the bar and the judge's reason; a failing
            grade when the call fails with a coded error or the reply cannot be parsed;
            a not-graded verdict, without calling the model, when the rubric needs a
            reference the case lacks.

        """
        if self._prompt.needs_reference and REFERENCE_KEY not in case.expected:
            return GradeResult.abstain(
                NAME, f"eval case {case.id!r} has no expected {REFERENCE_KEY!r}"
            )
        messages = self._prompt.render(case, output)
        try:
            call = LLMConfig(temperature=0.0, max_tokens=_VERDICT_TOKENS)
            reply = await self._llm.complete(messages, call)
        except AppError as exc:
            return _failed(exc, exc.message)
        try:
            score, reason = self._prompt.parse(reply.content)
        except AppError as exc:
            return _failed(exc, f"{exc.message}: {reply.content}")
        return GradeResult(NAME, score, passed=score >= self._pass, rationale=reason)
