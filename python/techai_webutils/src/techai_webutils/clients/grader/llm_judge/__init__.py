"""The ``llm_judge`` grader: an injected judge model grades an answer by a rubric prompt.

Eval context only; never on the request path.
"""

from techai_webutils.clients.grader.llm_judge.grader import LlmJudgeGrader
from techai_webutils.clients.grader.llm_judge.prompt import (
    DEFAULT_RUBRIC,
    REPLY_FORMAT,
    JudgePrompt,
)

__all__ = ["DEFAULT_RUBRIC", "REPLY_FORMAT", "JudgePrompt", "LlmJudgeGrader"]
