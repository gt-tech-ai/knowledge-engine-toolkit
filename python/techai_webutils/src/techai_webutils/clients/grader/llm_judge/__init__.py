"""The ``llm_judge`` grader: an injected judge model grades an answer by a rubric prompt.

Two rubrics are built in: ``reference`` grades against the case's reference answer, and
``grounded`` grades against the sources the output carries, with no reference (for
sampled live answers). Eval context only; never on the request path.
"""

from techai_webutils.clients.grader.llm_judge.grader import LlmJudgeGrader
from techai_webutils.clients.grader.llm_judge.prompt import (
    DEFAULT_RUBRIC,
    GROUNDED_RUBRIC,
    REPLY_FORMAT,
    JudgePrompt,
    JudgeRubric,
)

__all__ = [
    "DEFAULT_RUBRIC",
    "GROUNDED_RUBRIC",
    "REPLY_FORMAT",
    "JudgePrompt",
    "JudgeRubric",
    "LlmJudgeGrader",
]
