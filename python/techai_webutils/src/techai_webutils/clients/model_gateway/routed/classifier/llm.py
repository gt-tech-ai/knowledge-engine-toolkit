"""The ``llm`` route classifier: the teacher that labels the requests the student doubts.

A structured-output call to an ``LLMProvider``. The system prompt is versioned package
data (``prompts/<TEACHER_PROMPT_VERSION>.txt``) with the route catalog rendered in as a
closed list of classes — each class's description and exemplars — and the query goes in
the user message. The reply must be one JSON object naming a catalog class, a complexity,
a confidence and the five needs; anything else (unparseable, off-catalog, an unknown
complexity) is no label, counted ``llm_classifier_parse_failed``.

The teacher normally runs behind the ``tiered`` composition, after ``Route`` has
returned (:meth:`LlmRouteClassifier.label`). Used as the inline classifier, a failed or
unparseable call degrades to the fallback's route.
"""

from __future__ import annotations

import json
from importlib import resources
from string import Template
from typing import TYPE_CHECKING, cast, final

from techai_webutils.core.interfaces.llm import LLMConfig, LLMMessage
from techai_webutils.core.types.route_classifier import COMPLEXITY_LEVELS, NEEDS
from techai_webutils.core.types.routing import Classification, PlanRequirements
from techai_webutils.foundation.logger import get_logger

if TYPE_CHECKING:
    from collections.abc import Mapping

    from techai_webutils.core.interfaces.llm import LLMProvider
    from techai_webutils.core.interfaces.metrics import MetricCounter
    from techai_webutils.core.interfaces.model_gateway import RouteContext
    from techai_webutils.core.interfaces.routing import RouteClassifier
    from techai_webutils.core.types.route_classifier import QueryEmbedding
    from techai_webutils.core.types.routing import Route

logger = get_logger(__name__)

TEACHER_PROMPT_VERSION = "teacher_v1"
"""The teacher prompt's version, stamped on every label it produces."""

PARSE_FAILED = "llm_classifier_parse_failed"
"""The classifier event counted when a reply is not a label."""

_KIND = "llm"
"""The name this classifier reports as ``Classification.classifier``."""

_DEFAULT_CONFIG = LLMConfig(temperature=0.0, max_tokens=256)
"""A deterministic, short call: the reply is one small JSON object."""


def _system_prompt(routes: Mapping[str, Route]) -> str:
    """Render the versioned teacher prompt with the route catalog as its class list.

    Args:
        routes: The route catalog.

    Returns:
        The system prompt.

    """
    template = (
        resources
        .files(__package__ or __name__)
        .joinpath("prompts", f"{TEACHER_PROMPT_VERSION}.txt")
        .read_text(encoding="utf-8")
    )
    lines: list[str] = []
    for name, route in sorted(routes.items()):
        line = f"- {name}: {route.description}" if route.description else f"- {name}"
        if route.exemplars:
            line += " Examples: " + "; ".join(json.dumps(e) for e in route.exemplars)
        lines.append(line)
    return Template(template).substitute(classes="\n".join(lines))


def _json_object(reply: str) -> dict[str, object] | None:
    """Return the JSON object in ``reply`` (fences and chatter around it are ignored).

    Args:
        reply: The model's reply.

    Returns:
        The object, or ``None`` when the reply holds none.

    """
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        parsed = cast("object", json.loads(reply[start : end + 1]))
    except ValueError:
        return None
    return cast("dict[str, object]", parsed) if isinstance(parsed, dict) else None


def _requirements(raw: object) -> PlanRequirements | None:
    """Return the needs ``raw`` states (absent needs are false); ``None`` if malformed.

    Args:
        raw: The reply's ``requirements`` value.

    Returns:
        The needs, or ``None`` when ``raw`` is not an object of booleans.

    """
    if raw is None:
        return PlanRequirements()
    if not isinstance(raw, dict):
        return None
    fields = cast("dict[str, object]", raw)
    needs: dict[str, bool] = {}
    for need in NEEDS:
        value = fields.get(f"needs_{need}", False)
        if not isinstance(value, bool):
            return None
        needs[need] = value
    return PlanRequirements(**needs)


def parse_label(reply: str, classes: frozenset[str]) -> Classification | None:
    """Return the label a teacher reply states, or ``None`` when it states none.

    Args:
        reply: The model's reply.
        classes: The route catalog's class names (the closed enum).

    Returns:
        The label (confidence clamped to ``[0, 1]``), or ``None`` for a reply that is
        not one JSON object, names a class off the catalog or an unknown complexity, or
        has malformed needs.

    """
    fields = _json_object(reply)
    if fields is None:
        return None
    task_class = fields.get("task_class")
    complexity = fields.get("complexity", "medium")
    requirements = _requirements(fields.get("requirements"))
    if (
        not isinstance(task_class, str)
        or task_class not in classes
        or complexity not in COMPLEXITY_LEVELS
        or requirements is None
    ):
        return None
    confidence = fields.get("confidence")
    score = (
        float(confidence)
        if isinstance(confidence, int | float) and not isinstance(confidence, bool)
        else 0.0
    )
    return Classification(
        route=task_class,
        confidence=min(max(score, 0.0), 1.0),
        complexity=str(complexity),
        requirements=requirements,
        classifier=_KIND,
    )


@final
class LlmRouteClassifier:
    """Labels a query with one call to an LLM over the versioned teacher prompt."""

    def __init__(
        self,
        routes: Mapping[str, Route],
        llm: LLMProvider,
        fallback: RouteClassifier,
        *,
        config: LLMConfig | None = None,
        events: MetricCounter | None = None,
    ) -> None:
        """Render the prompt once and bind the LLM, the fallback and the counter.

        Args:
            routes: The route catalog (the closed class list).
            llm: The teacher model (inside the cloud boundary).
            fallback: Answers ``classify`` when the call fails or is no label.
            config: The call's config; default deterministic and short.
            events: ``routed_classifier_events_total``; ``None`` counts nothing.

        """
        self._classes = frozenset(routes)
        self._system = _system_prompt(routes)
        self._llm = llm
        self._fallback = fallback
        self._config = config or _DEFAULT_CONFIG
        self._events = events

    @property
    def prompt_version(self) -> str:
        """The teacher prompt's version, stamped on each label's training sample."""
        return TEACHER_PROMPT_VERSION

    async def label(self, query: str) -> Classification | None:
        """Ask the teacher for ``query``'s label.

        Args:
            query: The query text (sent to the model, never logged).

        Returns:
            The label, or ``None`` when the reply is not one (counted
            ``llm_classifier_parse_failed``). A provider error propagates; the caller
            counts it as a failed teacher job.

        """
        response = await self._llm.complete(
            [
                LLMMessage(role="system", content=self._system),
                LLMMessage(role="user", content=query),
            ],
            self._config,
        )
        verdict = parse_label(response.content, self._classes)
        if verdict is None and self._events is not None:
            self._events.increment(event=PARSE_FAILED)
        return verdict

    async def classify(
        self,
        ctx: RouteContext,
        query: str,
        *,
        embedding: QueryEmbedding | None = None,
    ) -> Classification:
        """Return the teacher's label, else the fallback's route marked degraded.

        Args:
            ctx: The request's routing context.
            query: The query.
            embedding: Ignored (the teacher reads the text).

        Returns:
            The label, or the fallback's route with ``degraded=True`` when the call
            fails or its reply is not a label.

        """
        try:
            verdict = await self.label(query)
        except Exception:
            logger.exception("teacher classification failed")
            verdict = None
        if verdict is not None:
            return verdict
        fallback = await self._fallback.classify(ctx, query, embedding=embedding)
        return Classification(
            route=fallback.route, confidence=0.0, degraded=True, classifier=_KIND
        )
