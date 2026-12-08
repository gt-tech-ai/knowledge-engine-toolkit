"""Unit tests for the ``llm`` route classifier (the teacher) with the LLM port mocked."""

from __future__ import annotations

from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from techai_webutils.clients.model_gateway.routed.classifier.llm import (
    TEACHER_PROMPT_VERSION,
    LlmRouteClassifier,
)
from techai_webutils.clients.model_gateway.routed.classifier.stub import (
    StubRouteClassifier,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.llm import LLMMessage, LLMProvider, LLMResponse
from techai_webutils.core.interfaces.metrics import MetricCounter
from techai_webutils.core.interfaces.model_gateway import RouteContext
from techai_webutils.core.types.routing import PlanRequirements, Route

_CTX = RouteContext(step="generate", tenant_id="org-1")
_ROUTES = {
    "extraction": Route(
        "extraction",
        "m/a",
        exemplars=("pull the dates out of this",),
        description="Pull fields out of text.",
    ),
    "synthesis": Route("synthesis", "m/b", description="Combine sources into an answer."),
}
_LABEL = (
    '```json\n{"task_class": "extraction", "complexity": "low", "confidence": 1.4,'
    ' "requirements": {"needs_json": true}}\n```'
)


def _teacher(
    *replies: str | Exception,
) -> tuple[LlmRouteClassifier, AsyncMock, MagicMock]:
    """Return a teacher whose LLM answers ``replies`` in order.

    Args:
        *replies: Each call's reply text, or an error the call raises.

    Returns:
        The teacher, the mocked ``complete`` and the mocked counter's ``increment``.

    """
    complete = AsyncMock(
        side_effect=[
            r
            if isinstance(r, Exception)
            else LLMResponse(
                content=r,
                model="m",
                input_tokens=0,
                output_tokens=0,
                finish_reason="stop",
            )
            for r in replies
        ]
    )
    llm = MagicMock(spec=LLMProvider)
    llm.complete = complete
    increment = MagicMock()
    events = MagicMock(spec=MetricCounter)
    events.increment = increment
    teacher = LlmRouteClassifier(
        _ROUTES,
        llm,
        StubRouteClassifier(frozenset({"generate"}), "generate"),
        events=events,
    )
    return teacher, complete, increment


@pytest.mark.asyncio
async def test_teacher_labels_from_a_catalog_prompt() -> None:
    """Test that the teacher sends the versioned catalog prompt and parses its label.

    **Why this test is important:**
      - The label trains the student; the prompt must present the catalog as the
        closed class list, and the query must reach the model only as the user turn.

    **What it tests:**
      - the system prompt lists both classes with descriptions and exemplars
      - a fenced JSON reply parses to ``extraction`` / ``low`` / json, confidence
        clamped to 1.0
    """
    teacher, complete, increment = _teacher(_LABEL)

    label = await teacher.label("when was the contract signed?")

    sent = complete.await_args
    assert sent is not None
    messages = cast("list[LLMMessage]", sent.args[0])
    assert TEACHER_PROMPT_VERSION == "teacher_v1"
    assert "- extraction: Pull fields out of text." in messages[0].content
    assert '"pull the dates out of this"' in messages[0].content
    assert "- synthesis: Combine sources into an answer." in messages[0].content
    assert (messages[1].role, messages[1].content) == (
        "user",
        "when was the contract signed?",
    )
    assert label is not None
    assert (label.route, label.complexity, label.confidence) == ("extraction", "low", 1.0)
    assert label.requirements == PlanRequirements(json=True)
    increment.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        "I think it's extraction.",
        '{"task_class": "poetry", "confidence": 0.9}',
        '{"task_class": "extraction", "complexity": "extreme"}',
        '{"task_class": "extraction", "requirements": {"needs_json": "yes"}}',
        '["extraction"]',
    ],
    ids=["prose", "off-catalog", "bad-complexity", "bad-needs", "not-an-object"],
)
async def test_teacher_refuses_a_reply_that_is_not_a_label(reply: str) -> None:
    """Test that a malformed or off-catalog reply is no label, and is counted.

    **Why this test is important:**
      - A wrong label poisons the training set; a class outside the catalog cannot be
        routed at all. Dropping it (and counting it) is the only safe answer.

    **What it tests:**
      - ``label`` returns ``None`` and counts ``llm_classifier_parse_failed`` once

    Args:
        reply: The teacher model's reply.

    """
    teacher, _, increment = _teacher(reply)

    label = await teacher.label("q")

    assert label is None
    increment.assert_called_once_with(event="llm_classifier_parse_failed")


@pytest.mark.asyncio
async def test_teacher_classify_degrades_to_the_fallback() -> None:
    """Test that the teacher used inline never fails a request.

    **Why this test is important:**
      - A classifier outage must route by the step, never raise into ``Route``.

    **What it tests:**
      - a provider error and an off-catalog reply each answer the step's route with
        ``degraded=True``; a good reply answers its label
    """
    teacher, _, _ = _teacher(
        AppError(ErrorCode.UNAVAILABLE, "bedrock down"), '{"task_class": "nope"}', _LABEL
    )

    failed = await teacher.classify(_CTX, "q")
    unparsed = await teacher.classify(_CTX, "q")
    labelled = await teacher.classify(_CTX, "q")

    assert (failed.route, failed.degraded) == ("generate", True)
    assert (unparsed.route, unparsed.degraded) == ("generate", True)
    assert (labelled.route, labelled.degraded) == ("extraction", False)
