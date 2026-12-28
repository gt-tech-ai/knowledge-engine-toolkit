"""Unit tests for the ``composite`` grader and its config.

Why this test is important:
    A composite grader is what an eval suite gates on when one answer is judged on
    several aspects at once (citations, faithfulness, ranking). A wrong weighted mean, a
    pass that ignores a required aspect, or one broken child that sinks the whole run
    would make every gate built on it lie.

What it tests:
    The config's coded rejections, the exact weighted mean, the AND over required
    children, that each child's verdict is kept, that a raising child is contained, and
    that ``grader_from_config`` builds composites recursively up to a depth of three.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from techai_webutils.clients.grader import GraderConfig, GraderKind, grader_from_config
from techai_webutils.clients.grader.code import CheckSpec
from techai_webutils.clients.grader.composite import CompositeGrader
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.dataset import EvalCase
from techai_webutils.core.interfaces.grader import EvalOutput
from techai_webutils.core.interfaces.llm import LLMProvider

if TYPE_CHECKING:
    from collections.abc import Mapping

_CASE = EvalCase(
    id="q-1",
    inputs={"query": "Which policies cover PTO?"},
    expected={"relevant": json.dumps(["doc-a", "doc-b"])},
    metadata={},
)
"""A case with two relevant documents."""

_OUTPUT = EvalOutput(
    answer="See the handbook.",
    citations=("doc-a",),
    trace_id="t",
    retrieved=("doc-a", "doc-x"),
)
"""An output that ranks one of the two relevant documents: recall@2 is 0.5."""

_BROKEN_CASE = EvalCase(
    id="q-2", inputs={"query": "?"}, expected={"reference_answer": "r"}, metadata={}
)
"""A case with a reference answer but no relevance judgments, on which a ranking grader
raises."""


def _stub(aspect: str) -> GraderConfig:
    """Return a stub child (always 1.0, passes) labelled ``aspect``.

    Args:
        aspect: The child's aspect.

    Returns:
        The child config.

    """
    return GraderConfig(kind=GraderKind.STUB, aspect=aspect)


def _recall(aspect: str) -> GraderConfig:
    """Return a recall@2 child (0.5 on ``_OUTPUT``, fails at 0.9) labelled ``aspect``.

    Args:
        aspect: The child's aspect.

    Returns:
        The child config.

    """
    return GraderConfig(kind=GraderKind.RANKING, aspect=aspect, metric="recall", k=2)


def _composite(
    *children: GraderConfig,
    weights: Mapping[str, float] | None = None,
    required: frozenset[str] | None = None,
    aspect: str = "",
) -> GraderConfig:
    """Return a composite config over ``children``.

    Args:
        *children: The child grader configs.
        weights: Per-aspect weights, or ``None`` for equal weights.
        required: The aspects that must pass, or ``None`` for none.
        aspect: The composite's own aspect.

    Returns:
        The composite config.

    """
    return GraderConfig(
        kind=GraderKind.COMPOSITE,
        aspect=aspect,
        children=children,
        weights=weights or {},
        required=required or frozenset(),
    )


@pytest.mark.parametrize(
    ("children", "weights", "required"),
    [
        pytest.param((), {}, frozenset(), id="no-children"),
        pytest.param(
            (_stub("a"), _stub("b")), {"a": -1.0, "b": 1.0}, frozenset(), id="neg"
        ),
        pytest.param(
            (_stub("a"), _stub("b")), {"a": 0.0, "b": 0.0}, frozenset(), id="zero"
        ),
        pytest.param(
            (_stub("a"), _stub("b")), {"a": 1.0, "c": 1.0}, frozenset(), id="w-key"
        ),
        pytest.param((_stub("a"), _stub("b")), {"a": 1.0}, frozenset(), id="w-missing"),
        pytest.param((_stub("a"), _stub("b")), {}, frozenset({"c"}), id="req-key"),
        pytest.param((_stub("a"), _stub("a")), {}, frozenset(), id="dup-aspect"),
    ],
)
def test_composite_config_rejects_invalid_shapes(
    children: tuple[GraderConfig, ...],
    weights: dict[str, float],
    required: frozenset[str],
) -> None:
    """A malformed composite config is ``INVALID_INPUT`` at construction.

    Why this test is important:
        A composite read from YAML is validated once, when it is built, so a typo in an
        aspect or a weight fails the eval run's start, not its gate.

    What it tests:
        No children, a negative weight, weights summing to 0, a ``weights`` key naming no
        child, ``weights`` leaving a child out, a ``required`` key naming no child, and
        two children sharing an aspect each raise ``AppError(INVALID_INPUT)``.

    Args:
        children: The child grader configs.
        weights: The per-aspect weights.
        required: The aspects that must pass.

    """
    with pytest.raises(AppError) as exc:
        _ = _composite(*children, weights=weights, required=required)
    assert exc.value.code == ErrorCode.INVALID_INPUT


def test_composite_config_copies_its_weights() -> None:
    """A composite config keeps its own copy of the weights it validated.

    Why this test is important:
        The config is validated once; a weights mapping mutated afterwards would bypass
        that validation.

    What it tests:
        Changing the caller's dict after construction does not change the config's
        weights.
    """
    source = {"a": 1.0, "b": 1.0}
    config = _composite(_stub("a"), _stub("b"), weights=source)
    source["a"] = 5.0
    assert config.weights["a"] == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_composite_weighted_mean_exact() -> None:
    """The composite score is the weighted mean of its children's scores.

    Why this test is important:
        The score is compared against a baseline across runs; an off-by-weight mean
        would move every gate.

    What it tests:
        Weights 0.6 (a stub at 1.0) and 0.4 (recall@2 at 0.5) give exactly 0.8; with no
        weights the same children give the plain mean 0.75.
    """
    weighted = grader_from_config(
        _composite(_stub("a"), _recall("b"), weights={"a": 0.6, "b": 0.4})
    )
    equal = grader_from_config(_composite(_stub("a"), _recall("b")))

    assert (await weighted.grade(_CASE, _OUTPUT)).score == pytest.approx(0.8, abs=1e-12)
    assert (await equal.grade(_CASE, _OUTPUT)).score == pytest.approx(0.75, abs=1e-12)


@pytest.mark.asyncio
async def test_composite_required_and() -> None:
    """A composite passes when every required child passes.

    Why this test is important:
        A suite marks the aspects that must hold (a citation check) apart from those
        that only weigh in; a failing optional aspect must not fail the answer.

    What it tests:
        With ``required={"a"}`` a failing ``b`` still passes; with ``required={"b"}`` it
        fails; with no ``required`` every child must pass, so it fails, and the
        rationale names only the failing child.
    """
    only_a = grader_from_config(
        _composite(_stub("a"), _recall("b"), required=frozenset({"a"}))
    )
    only_b = grader_from_config(
        _composite(_stub("a"), _recall("b"), required=frozenset({"b"}))
    )
    every = grader_from_config(_composite(_stub("a"), _recall("b")))

    assert (await only_a.grade(_CASE, _OUTPUT)).passed
    assert not (await only_b.grade(_CASE, _OUTPUT)).passed
    result = await every.grade(_CASE, _OUTPUT)
    assert not result.passed
    assert result.rationale == "b: 1 of 2 relevant in the top 2"


@pytest.mark.asyncio
async def test_composite_preserves_child_grades() -> None:
    """The composite keeps each child's own verdict.

    Why this test is important:
        A report shows why a composite failed per aspect; flattening the children away
        would hide which aspect regressed.

    What it tests:
        ``components`` holds the children's results in config order, with their own
        names and scores, each labelled with its config aspect (``cited``, ``judge``)
        while ``grader`` still names the kind, and the composite is named
        ``composite`` with an empty aspect of its own.
    """
    grader = grader_from_config(_composite(_stub("cited"), _recall("judge")))

    result = await grader.grade(_CASE, _OUTPUT)

    assert result.grader == "composite"
    assert not result.aspect
    assert [(c.grader, c.score) for c in result.components] == [
        ("stub", 1.0),
        ("recall@2", 0.5),
    ]
    assert tuple(c.aspect for c in result.components) == ("cited", "judge")


@pytest.mark.asyncio
async def test_composite_labels_a_raising_child_and_an_ungraded_one() -> None:
    """Test that a raising child and an ungraded child carry their aspects.

    Why this test is important:
        A report keys each component by its aspect; a component that lost its label on
        the error or ungraded path would be filed under its kind and collide with a
        sibling of the same kind.

    What it tests:
        Over a stub (``ok``), a ranking child that raises on a case without judgments
        (``broken``) and an ``exact_match`` child that leaves the case ungraded
        (``unmatched``), the components carry those aspects in config order; the
        raising one keeps ``grader`` set to its aspect, and the ungraded one keeps
        ``graded=False``.
    """
    case = EvalCase(id="q-4", inputs={"query": "?"}, expected={}, metadata={})
    grader = grader_from_config(
        _composite(_stub("ok"), _recall("broken"), _exact("unmatched"))
    )

    result = await grader.grade(case, _OUTPUT)

    assert [c.aspect for c in result.components] == ["ok", "broken", "unmatched"]
    assert result.components[1].grader == "broken"
    assert not result.components[2].graded


@pytest.mark.asyncio
async def test_composite_child_raise_is_contained() -> None:
    """A child that raises becomes a failing, zero-scored component.

    Why this test is important:
        One broken grader (an unreadable case, a judge outage) must cost its own aspect,
        not abort the other aspects' verdicts or the run.

    What it tests:
        A ranking child raising ``INVALID_INPUT`` on a case without judgments yields a
        component named by its aspect, scored 0, failing, with rationale
        ``grader error: invalid_input``; an uncoded exception from a judge model is
        reported as ``internal``; the stub sibling still scores 1.0.
    """
    llm = cast("MagicMock", create_autospec(LLMProvider, instance=True))
    cast("AsyncMock", llm.complete).side_effect = RuntimeError("boom")
    config = _composite(
        _stub("a"),
        _recall("b"),
        GraderConfig(kind=GraderKind.LLM_JUDGE, aspect="j"),
        weights={"a": 1.0, "b": 1.0, "j": 2.0},
    )
    grader = grader_from_config(config, llm=cast("LLMProvider", llm))

    result = await grader.grade(_BROKEN_CASE, _OUTPUT)

    by_name = {c.grader: c for c in result.components}
    assert by_name["stub"].score == pytest.approx(1.0)
    assert by_name["j"].rationale == f"grader error: {ErrorCode.INTERNAL}"
    assert (by_name["b"].score, by_name["b"].passed) == (0.0, False)
    assert by_name["b"].rationale == f"grader error: {ErrorCode.INVALID_INPUT}"
    assert result.score == pytest.approx(0.25, abs=1e-12)
    assert not result.passed


def test_builder_builds_a_composite_and_caps_depth() -> None:
    """``grader_from_config`` builds composites recursively, at most three deep.

    Why this test is important:
        A composite is read from YAML; a self-referencing anchor would otherwise recurse
        until the process runs out of stack.

    What it tests:
        A two-child config builds a ``CompositeGrader``; three nested composites build,
        and a nested composite's component is labelled by the outer aspect while its
        own components keep their aspects; four raise ``AppError(INVALID_INPUT)``.
    """
    level3 = _composite(_composite(_composite(_stub("x"), aspect="l3"), aspect="l2"))
    level4 = _composite(level3.children[0], aspect="l1")

    assert isinstance(
        grader_from_config(_composite(_stub("a"), _recall("b"))), CompositeGrader
    )
    assert isinstance(grader_from_config(level3), CompositeGrader)
    nested = asyncio.run(
        grader_from_config(
            _composite(_stub("top"), _composite(_stub("inner"), aspect="outer"))
        ).grade(_CASE, _OUTPUT)
    )
    assert [c.aspect for c in nested.components] == ["top", "outer"]
    assert [c.aspect for c in nested.components[1].components] == ["inner"]
    with pytest.raises(AppError) as exc:
        _ = grader_from_config(_composite(level4))
    assert exc.value.code == ErrorCode.INVALID_INPUT


def _exact(aspect: str) -> GraderConfig:
    """Return an ``exact_match`` code child labelled ``aspect``.

    Args:
        aspect: The child's aspect.

    Returns:
        The child config; it leaves a case with no reference answer ungraded.

    """
    return GraderConfig(
        kind=GraderKind.CODE, aspect=aspect, checks=(CheckSpec(name="exact_match"),)
    )


@pytest.mark.asyncio
async def test_composite_combines_only_the_graded_children() -> None:
    """Test that an ungraded child is left out of the score, the pass and the weights.

    Why this test is important:
        A case missing one aspect's reference must be judged on the aspects it can be
        graded on; a 0 for the missing one would drag every such case down.

    What it tests:
        A stub (1.0, weight 1) with an ``exact_match`` child (ungraded: weight 3) scores
        1.0 and passes, the rationale names the ungraded aspect, and the component keeps
        ``graded=False``; when every child is ungraded the composite is not graded;
        when only zero-weight children graded, their plain mean is the score (no
        division by a zero weight).
    """
    both = grader_from_config(
        _composite(_stub("a"), _exact("e"), weights={"a": 1.0, "e": 3.0})
    )
    unweighted = grader_from_config(
        _composite(_stub("a"), _exact("e"), weights={"a": 0.0, "e": 3.0})
    )
    only_ungraded = grader_from_config(_composite(_exact("e1"), _exact("e2")))
    case = EvalCase(id="q-3", inputs={"query": "?"}, expected={}, metadata={})

    mixed = await both.grade(case, _OUTPUT)
    none = await only_ungraded.grade(case, _OUTPUT)
    zero_weight = await unweighted.grade(case, _OUTPUT)

    assert (mixed.graded, mixed.passed) == (True, True)
    assert mixed.score == pytest.approx(1.0)
    assert "ungraded e:" in mixed.rationale
    assert [c.graded for c in mixed.components] == [True, False]
    assert (none.graded, none.passed, none.score) == (False, False, 0.0)
    assert "e1:" in none.rationale
    assert "e2:" in none.rationale
    assert (zero_weight.graded, zero_weight.score) == (True, pytest.approx(1.0))
