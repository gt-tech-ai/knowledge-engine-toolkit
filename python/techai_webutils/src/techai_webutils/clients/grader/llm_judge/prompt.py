"""The ``llm_judge`` grader's prompt: an injected rubric and a strict JSON verdict.

``JudgePrompt`` renders an eval case and an output into judge messages (the rubric and the
reply format as the system message; the question, the reference answer, the answer and
its citations as the user message) and parses the judge's reply. The reply must be a JSON
object ``{"score": <number in [0, 1]>, "reason": "<text>"}``, optionally inside a code
fence; anything else is ``INVALID_INPUT``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.llm import LLMMessage

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.dataset import EvalCase
    from techai_webutils.core.interfaces.grader import EvalOutput

DEFAULT_RUBRIC = (
    "You grade an assistant's answer to a question about an organization's documents. "
    "Score how well the answer is correct against the reference answer and faithful to "
    "the sources it cites: 1 when it is fully correct and supported, 0 when it is wrong "
    "or unsupported, and a value between for a partly correct answer."
)
"""The embedded rubric, used until a versioned ``eval.judge.*`` prompt is injected."""
REPLY_FORMAT = (
    'Reply with one JSON object and nothing else: {"score": <a number from 0 to 1>, '
    '"reason": "<one sentence>"}.'
)
"""The reply format appended to every rubric (what ``JudgePrompt.parse`` accepts)."""
REFERENCE_KEY = "reference_answer"
"""The eval case's ``expected`` key holding the reference answer the default rubric
grades against."""
_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
"""The outermost braces of a reply, so a fenced or prefixed object still parses."""


@dataclass(frozen=True, slots=True)
class JudgePrompt:
    """The rubric the judge grades by, and the version stamped on its verdicts."""

    rubric: str = DEFAULT_RUBRIC
    """What the judge scores and how; ``REPLY_FORMAT`` is appended to it."""
    version: str = "judge-default-v1"
    """The rubric's version (a prompt-store version once one is injected)."""
    needs_reference: bool = False
    """Whether the rubric grades against ``expected["reference_answer"]``: a case without
    one is then left ungraded and the judge model is never called. The built-in
    reference rubric sets it."""

    def render(self, case: EvalCase, output: EvalOutput) -> list[LLMMessage]:
        """Return the judge messages for ``output`` answering ``case``.

        Args:
            case: The eval case (``inputs["query"]``, ``expected["reference_answer"]``).
            output: The answer and its citations.

        Returns:
            The system rubric and the user message to judge.

        """
        reference = case.expected.get(REFERENCE_KEY, "(none)")
        cited = ", ".join(output.citations) or "(none)"
        user = (
            f"Question: {case.inputs.get('query', '')}\n"
            f"Reference answer: {reference}\n"
            f"Answer: {output.answer}\n"
            f"Cited sources: {cited}"
        )
        return [
            LLMMessage(role="system", content=f"{self.rubric}\n\n{REPLY_FORMAT}"),
            LLMMessage(role="user", content=user),
        ]

    @staticmethod
    def parse(text: str) -> tuple[float, str]:
        """Return the score and reason in the judge's reply ``text``.

        Args:
            text: The judge's reply.

        Returns:
            The score in ``[0, 1]`` and the judge's reason.

        Raises:
            AppError: ``INVALID_INPUT`` when the reply holds no JSON object, or its
                ``score`` is missing, not a number or outside ``[0, 1]``, or its
                ``reason`` is missing or empty.

        """
        found = _OBJECT.search(text)
        try:
            value = cast("object", json.loads(found.group(0) if found else text))
        except ValueError as exc:
            msg = "judge reply holds no JSON object"
            raise AppError(ErrorCode.INVALID_INPUT, msg) from exc
        verdict = cast("dict[str, object]", value) if isinstance(value, dict) else {}
        score, reason = verdict.get("score"), verdict.get("reason")
        if isinstance(score, bool) or not isinstance(score, int | float):
            msg = "judge reply has no numeric score"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        if not 0.0 <= score <= 1.0:
            msg = f"judge reply score {score} is outside [0, 1]"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        if not isinstance(reason, str) or not reason:
            msg = "judge reply has no reason"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        return float(score), reason
