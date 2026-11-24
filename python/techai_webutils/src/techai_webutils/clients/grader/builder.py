"""Config-selected ``Grader`` factory (the ``clients/audit/builder.py`` pattern).

``GraderConfig.kind`` selects ``stub`` (the default: always passes), ``parse`` (parse
quality against golden blocks, one ``ParseAspect`` per grader), ``ranking`` (a retrieval
ranking against relevance judgments, one ``RankingMetric`` at cutoff ``k`` per grader),
``code`` (deterministic checks of the answer, ``GraderConfig.checks``) or ``llm_judge``
(an injected judge ``LLMProvider`` scores the answer by a ``JudgePrompt`` rubric; eval
context only). ``code`` and ``llm_judge`` are imported lazily.
An unknown kind, a ``parse`` grader with no or an unknown aspect, a ``ranking`` grader
with an unknown metric or a cutoff below 1, a ``code`` grader with no, an unknown or a
misconfigured check, an ``llm_judge`` grader with no judge model, or a pass score outside
``[0, 1]`` raises
``AppError(INVALID_INPUT)``.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, cast

from techai_webutils.clients.grader.parse import ParseAspect, ParseGrader
from techai_webutils.clients.grader.ranking import RankingGrader, RankingMetric
from techai_webutils.clients.grader.stub import StubGrader
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.types.llm import LlmConfig

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from techai_webutils.clients.grader.code import CheckSpec
    from techai_webutils.clients.grader.llm_judge import JudgePrompt
    from techai_webutils.core.interfaces.grader import Grader
    from techai_webutils.core.interfaces.llm import LLMProvider


class GraderKind(StrEnum):
    """The built-in grader backends."""

    STUB = "stub"
    """Always passes with a perfect score (zero infrastructure)."""
    PARSE = "parse"
    """Scores one aspect of a parse against the case's golden blocks."""
    RANKING = "ranking"
    """Scores one ranking metric at a cutoff against the case's relevance judgments."""
    CODE = "code"
    """Runs deterministic checks of the answer (``GraderConfig.checks``), no I/O."""
    LLM_JUDGE = "llm_judge"
    """An injected judge model scores the answer by a rubric (eval context only)."""


@dataclass(frozen=True, slots=True)
class GraderConfig:
    """Grader configuration."""

    kind: str = GraderKind.STUB
    """A ``GraderKind`` value."""
    aspect: str = ""
    """The ``ParseAspect`` a ``parse`` grader scores; unused by other kinds."""
    metric: str = ""
    """The ``RankingMetric`` a ``ranking`` grader scores; unused by other kinds."""
    k: int = 10
    """The cutoff a ``ranking`` grader scores at, at least 1; unused by other kinds."""
    pass_score: float = 0.9
    """The score in ``[0, 1]`` a graded output must reach to pass; a ``code`` grader's
    checks each carry their own bar instead."""
    checks: tuple[CheckSpec, ...] = ()
    """The checks a ``code`` grader runs, in order; unused by other kinds."""
    judge_llm: LlmConfig = field(default_factory=LlmConfig)
    """The judge model an eval composition root builds (``new_llm_from_config``) and
    injects into an ``llm_judge`` grader: a cheaper model than the answering one. The
    factory never builds it."""

    def __post_init__(self) -> None:
        """Reject a pass score outside ``[0, 1]`` (``INVALID_INPUT``).

        Raises:
            AppError: Grader pass_score ``self.pass_score`` is outside [0, 1].

        """
        if not 0.0 <= self.pass_score <= 1.0:
            msg = f"grader pass_score {self.pass_score} is outside [0, 1]"
            raise AppError(ErrorCode.INVALID_INPUT, msg)


def grader_from_config(
    config: GraderConfig,
    *,
    llm: LLMProvider | None = None,
    judge_prompt: JudgePrompt | None = None,
) -> Grader:
    """Build the ``Grader`` selected by ``config.kind``.

    Args:
        config: The grader configuration.
        llm: The judge model an ``llm_judge`` grader calls; unused by other kinds.
        judge_prompt: The rubric an ``llm_judge`` grader sends; ``None`` keeps the
            embedded default.

    Returns:
        The ``Grader`` selected by ``config.kind``.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind, a ``parse`` kind with no or an
            unknown aspect, a ``ranking`` kind with an unknown metric or a cutoff below
            1, or an ``llm_judge`` kind with no ``llm``.

    """
    if config.kind == GraderKind.STUB:
        return StubGrader()
    if config.kind == GraderKind.CODE:
        return _code(config.checks)
    if config.kind == GraderKind.LLM_JUDGE:
        if llm is None:
            msg = "llm_judge grader requires a judge LLMProvider"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        return _llm_judge(llm, judge_prompt, config.pass_score)
    if config.kind == GraderKind.RANKING:
        return _ranking(config)
    if config.kind != GraderKind.PARSE:
        raise AppError(ErrorCode.INVALID_INPUT, f"unknown grader kind: {config.kind!r}")
    if config.aspect not in set(ParseAspect):
        msg = f"unknown parse grader aspect: {config.aspect!r}"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    return ParseGrader(ParseAspect(config.aspect), config.pass_score)


def _ranking(config: GraderConfig) -> Grader:
    """Build the ``ranking`` grader ``config`` names.

    Args:
        config: The grader's metric and cutoff.

    Returns:
        The ``ranking`` grader ``config`` names.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown metric or a cutoff below 1.

    """
    if config.metric not in set(RankingMetric):
        msg = f"unknown ranking grader metric: {config.metric!r}"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    if config.k < 1:
        msg = f"ranking grader k must be at least 1, got {config.k}"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    return RankingGrader(RankingMetric(config.metric), config.k, config.pass_score)


def _code(checks: Sequence[CheckSpec]) -> Grader:
    """Build the ``code`` grader running ``checks``, importing its package lazily.

    No checks, an unknown check or a bad check parameter is ``INVALID_INPUT``, raised by
    the ``code`` package.

    Args:
        checks: The configured checks.

    Returns:
        The ``code`` grader.

    """
    build = cast(
        "Callable[[Sequence[CheckSpec]], Grader]",
        importlib.import_module(
            "techai_webutils.clients.grader.code"
        ).code_grader_from_checks,
    )
    return build(checks)


def _llm_judge(llm: LLMProvider, prompt: JudgePrompt | None, pass_score: float) -> Grader:
    """Build the ``llm_judge`` grader, importing its package lazily.

    Args:
        llm: The judge model.
        prompt: The rubric; ``None`` keeps the embedded default.
        pass_score: The bar a judged score must reach.

    Returns:
        The ``llm_judge`` grader.

    """
    module = importlib.import_module("techai_webutils.clients.grader.llm_judge")
    prompt_cls = cast("Callable[[], JudgePrompt]", module.JudgePrompt)
    grader_cls = cast(
        "Callable[[LLMProvider, JudgePrompt, float], Grader]", module.LlmJudgeGrader
    )
    return grader_cls(llm, prompt or prompt_cls(), pass_score)
