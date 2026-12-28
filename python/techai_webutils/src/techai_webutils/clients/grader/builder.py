"""Config-selected ``Grader`` factory (the ``clients/audit/builder.py`` pattern).

``GraderConfig.kind`` selects ``stub`` (the default: always passes), ``parse`` (parse
quality against golden blocks, one ``ParseAspect`` per grader), ``ranking`` (a retrieval
ranking against relevance judgments, one ``RankingMetric`` at cutoff ``k`` per grader),
``code`` (deterministic checks of the answer, ``GraderConfig.checks``) or ``llm_judge``
(an injected judge ``LLMProvider`` scores the answer by a ``JudgePrompt`` rubric: the
injected prompt, else the built-in one ``GraderConfig.rubric`` names, ``reference`` or
``grounded``; eval context only) or ``composite`` (the weighted mean of child graders,
built recursively, passing when its required children pass). ``code``, ``llm_judge`` and
``composite`` are imported lazily.
An unknown kind, a ``parse`` grader with no or an unknown aspect, a ``ranking`` grader
with an unknown metric or a cutoff below 1, a ``code`` grader with no, an unknown or a
misconfigured check, an ``llm_judge`` grader with no judge model or an unknown rubric, a
malformed or more than
``MAX_COMPOSITE_DEPTH`` deep ``composite`` grader, or a pass score outside ``[0, 1]``
raises ``AppError(INVALID_INPUT)``.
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
    from collections.abc import Callable, Mapping, Sequence

    from techai_webutils.clients.grader.code import CheckSpec
    from techai_webutils.clients.grader.llm_judge import JudgePrompt, JudgeRubric
    from techai_webutils.core.interfaces.grader import Grader
    from techai_webutils.core.interfaces.llm import LLMProvider

    type _CompositeFactory = Callable[
        [Sequence[tuple[str, Grader]], Mapping[str, float], frozenset[str]], Grader
    ]
    """``CompositeGrader``'s constructor, as the lazy import returns it."""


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
    COMPOSITE = "composite"
    """The weighted mean of child graders; passes when its required children pass."""


MAX_COMPOSITE_DEPTH = 3
"""How many ``composite`` graders may nest, so a self-referencing YAML cannot recurse
forever."""


@dataclass(frozen=True, slots=True)
class GraderConfig:
    """Grader configuration."""

    kind: str = GraderKind.STUB
    """A ``GraderKind`` value."""
    aspect: str = ""
    """The ``ParseAspect`` a ``parse`` grader scores; for a ``composite`` child of any
    kind, the label its weight, its required mark and its rationale use (unique among
    its siblings)."""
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
    rubric: str = "reference"
    """The ``JudgeRubric`` an ``llm_judge`` grader uses when no prompt is injected:
    ``reference`` (grades against ``expected.reference_answer``) or ``grounded`` (grades
    against the output's sources); unused by other kinds."""
    children: tuple[GraderConfig, ...] = ()
    """A ``composite`` grader's children, in order; unused by other kinds."""
    weights: Mapping[str, float] = field(default_factory=dict[str, float])
    """Each ``composite`` child's weight, keyed by its aspect: every child, non-negative,
    with a positive sum. Empty weighs the children equally. The config keeps its own
    copy, so a caller's later change to the passed dict does not reach it (a plain dict,
    because Ray pickles configs and a ``MappingProxyType`` does not pickle)."""
    required: frozenset[str] = frozenset()
    """The aspects of the ``composite`` children that must pass; empty requires every
    child."""

    def __post_init__(self) -> None:
        """Reject a pass score outside ``[0, 1]`` or a malformed composite.

        Keeps a private copy of ``weights``.

        Raises:
            AppError: Grader pass_score ``self.pass_score`` is outside [0, 1].

        """
        if not 0.0 <= self.pass_score <= 1.0:
            msg = f"grader pass_score {self.pass_score} is outside [0, 1]"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        object.__setattr__(self, "weights", dict(self.weights))
        if self.kind == GraderKind.COMPOSITE:
            _validate_composite(self)


def _validate_composite(config: GraderConfig) -> None:
    """Reject a composite whose children, weights or required aspects disagree.

    Args:
        config: A ``composite`` grader configuration.

    Raises:
        AppError: ``INVALID_INPUT`` for no children, two children sharing an aspect, a
            ``weights`` or ``required`` key naming no child, weights leaving a child
            out, a negative weight, or weights summing to 0.

    """
    aspects = [child.aspect for child in config.children]
    known = set(aspects)
    problem = ""
    if not aspects:
        problem = "has no children"
    elif len(known) != len(aspects):
        problem = f"has children sharing an aspect: {aspects}"
    elif unknown := (set(config.weights) | config.required) - known:
        problem = f"names no child aspect: {sorted(unknown)}"
    elif config.weights and set(config.weights) != known:
        problem = f"weights leave out {sorted(known - set(config.weights))}"
    elif any(weight < 0 for weight in config.weights.values()):
        problem = "has a negative weight"
    elif config.weights and sum(config.weights.values()) <= 0:
        problem = "has weights summing to 0"
    if problem:
        raise AppError(ErrorCode.INVALID_INPUT, f"composite grader {problem}")


def grader_from_config(
    config: GraderConfig,
    *,
    llm: LLMProvider | None = None,
    judge_prompt: JudgePrompt | None = None,
    _depth: int = 1,
) -> Grader:
    """Build the ``Grader`` selected by ``config.kind``.

    Args:
        config: The grader configuration.
        llm: The judge model an ``llm_judge`` grader calls; unused by other kinds.
        judge_prompt: The rubric an ``llm_judge`` grader sends; ``None`` keeps the
            embedded default.
        _depth: How deep in a composite this grader sits (internal; 1 at the top).

    Returns:
        The ``Grader`` selected by ``config.kind``.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind, a ``parse`` kind with no or an
            unknown aspect, a ``ranking`` kind with an unknown metric or a cutoff below
            1, an ``llm_judge`` kind with no ``llm`` or an unknown rubric, or
            composites nested more than ``MAX_COMPOSITE_DEPTH`` deep.

    """
    if config.kind == GraderKind.COMPOSITE:
        if _depth > MAX_COMPOSITE_DEPTH:
            msg = f"composite graders nest more than {MAX_COMPOSITE_DEPTH} deep"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        children = [
            (
                child.aspect,
                grader_from_config(
                    child, llm=llm, judge_prompt=judge_prompt, _depth=_depth + 1
                ),
            )
            for child in config.children
        ]
        return _composite(children, config.weights, config.required)
    if config.kind == GraderKind.STUB:
        return StubGrader()
    if config.kind == GraderKind.CODE:
        return _code(config.checks)
    if config.kind == GraderKind.LLM_JUDGE:
        if llm is None:
            msg = "llm_judge grader requires a judge LLMProvider"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        return _llm_judge(llm, judge_prompt, config.pass_score, config.rubric)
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


def _llm_judge(
    llm: LLMProvider, prompt: JudgePrompt | None, pass_score: float, rubric: str
) -> Grader:
    """Build the ``llm_judge`` grader, importing its package lazily.

    Args:
        llm: The judge model.
        prompt: The injected rubric prompt; ``None`` uses the built-in one ``rubric``
            names.
        pass_score: The bar a judged score must reach.
        rubric: The built-in rubric: ``reference`` grades against a reference answer (a
            case without one is left ungraded), ``grounded`` against the output's
            sources (an output without any is left ungraded).

    Returns:
        The ``llm_judge`` grader.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown rubric.

    """
    module = importlib.import_module("techai_webutils.clients.grader.llm_judge")
    prompt_cls = cast("type[JudgePrompt]", module.JudgePrompt)
    grader_cls = cast(
        "Callable[[LLMProvider, JudgePrompt, float], Grader]", module.LlmJudgeGrader
    )
    rubrics = cast("type[JudgeRubric]", module.JudgeRubric)
    if rubric not in set(rubrics):
        msg = f"unknown llm_judge rubric: {rubric!r}"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    built_in: dict[JudgeRubric, Callable[[], JudgePrompt]] = {
        rubrics.REFERENCE: lambda: prompt_cls(needs_reference=True),
        rubrics.GROUNDED: prompt_cls.grounded,
    }
    if prompt is None:
        prompt = built_in[rubrics(rubric)]()
    return grader_cls(llm, prompt, pass_score)


def _composite(
    children: Sequence[tuple[str, Grader]],
    weights: Mapping[str, float],
    required: frozenset[str],
) -> Grader:
    """Build the ``composite`` grader over built children, importing it lazily.

    Args:
        children: ``(aspect, grader)`` pairs, in config order.
        weights: Each aspect's weight; empty weighs the children equally.
        required: The aspects that must pass; empty requires every child.

    Returns:
        The ``composite`` grader.

    """
    grader_cls = cast(
        "_CompositeFactory",
        importlib.import_module(
            "techai_webutils.clients.grader.composite"
        ).CompositeGrader,
    )
    return grader_cls(children, weights, required)
