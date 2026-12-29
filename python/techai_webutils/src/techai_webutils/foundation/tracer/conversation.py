"""Conversation threading: one trace per turn, grouped by id.

Each turn links to the previous one.

The edge that owns a conversation puts three W3C baggage members on each turn's request;
every service reads them back, stamps its root span and links it to the previous turn's
root span:

- baggage ``conversation.id`` — an opaque id matching ``^[A-Za-z0-9_-]{1,64}$`` (never
  PII);
- baggage ``turn.index`` — the turn's 0-based position in the conversation;
- baggage ``turn.prev_traceparent`` — the previous turn's root span as a W3C
  ``traceparent``.

Span attributes ``conversation.id`` and ``turn.index`` (the first two members' own
names); one span link to the previous root. A missing or malformed id or index yields no
conversation (an unthreaded trace); a malformed ``traceparent`` keeps the conversation and
drops only the link.

For one release the reader also accepts the previous member names
(``LEGACY_BAGGAGE_*``), so a writer still on them keeps threading during a rollout. The
set is chosen first, by the presence of the new ``conversation.id`` member (else the
previous set), and only that set is read: the two are never mixed into one conversation.
``testdata/tracer/conversation_vectors.json`` pins this with the Go writer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from opentelemetry import baggage, trace
from opentelemetry.trace import Link
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

if TYPE_CHECKING:
    from opentelemetry.context import Context
    from opentelemetry.trace import Span, SpanContext

BAGGAGE_CONVERSATION_ID = "conversation.id"
"""Baggage key carrying the conversation id."""
BAGGAGE_TURN_INDEX = "turn.index"
"""Baggage key carrying the 0-based turn index."""
BAGGAGE_PREV_TRACEPARENT = "turn.prev_traceparent"
"""Baggage key carrying the previous turn's root span as a W3C ``traceparent``."""

LEGACY_BAGGAGE_CONVERSATION_ID = "vv.conversation.id"
"""The previous member name of the conversation id: read for one release, removed in the
next."""
LEGACY_BAGGAGE_TURN_INDEX = "vv.turn.index"
"""The previous member name of the turn index: read for one release, removed in the
next."""
LEGACY_BAGGAGE_PREV_TRACEPARENT = "vv.prev.traceparent"
"""The previous member name of the previous turn's ``traceparent``: read for one
release, removed in the next."""

ATTR_CONVERSATION_ID = "conversation.id"
"""Span attribute stamped with the conversation id."""
ATTR_TURN_INDEX = "turn.index"
"""Span attribute stamped with the turn index."""

_CONVERSATION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
"""An acceptable conversation id: opaque, bounded, no PII-shaped characters."""

_TURN_INDEX = re.compile(r"[0-9]{1,9}")
"""An acceptable turn index: ASCII digits only (``str.isdigit`` would admit ``²``),
bounded."""

_PROPAGATOR = TraceContextTextMapPropagator()
"""Parses a ``traceparent`` value back into a span context."""


@dataclass(frozen=True, slots=True)
class ConversationContext:
    """The conversation a request belongs to, read from its baggage."""

    conversation_id: str
    """Opaque conversation id (``^[A-Za-z0-9_-]{1,64}$``)."""
    turn_index: int
    """0-based position of this turn in the conversation."""
    prev: SpanContext | None
    """The previous turn's root span, or ``None`` on the first turn."""


def _parse_traceparent(value: str) -> SpanContext | None:
    """Return the span context a W3C ``traceparent`` encodes.

    ``None`` when it is malformed.

    Args:
        value: The ``traceparent`` value.

    Returns:
        The span context a W3C ``traceparent`` encodes.

    """
    ctx = _PROPAGATOR.extract({"traceparent": value})
    span_context = trace.get_current_span(ctx).get_span_context()
    return span_context if span_context.is_valid else None


def _members(ctx: Context | None) -> tuple[str, str, str]:
    """Return the member keys to read: the new set when its id is present, else the old.

    Args:
        ctx: The context; ``None`` reads the current one.

    Returns:
        The id, turn index and previous ``traceparent`` member keys of one set.

    """
    if baggage.get_baggage(BAGGAGE_CONVERSATION_ID, ctx) is not None:
        return (BAGGAGE_CONVERSATION_ID, BAGGAGE_TURN_INDEX, BAGGAGE_PREV_TRACEPARENT)
    return (
        LEGACY_BAGGAGE_CONVERSATION_ID,
        LEGACY_BAGGAGE_TURN_INDEX,
        LEGACY_BAGGAGE_PREV_TRACEPARENT,
    )


def extract_conversation(ctx: Context | None = None) -> ConversationContext | None:
    """Read the conversation from ``ctx``'s baggage (the current context when ``None``).

    The new member set is read when its ``conversation.id`` is present, else the
    previous one; members of the two are never mixed. Returns ``None`` when the chosen
    set's id or turn index is missing or malformed.

    Args:
        ctx: The context; ``None`` reads the current one.

    Returns:
        The conversation from ``ctx``'s baggage (the current context when ``None``).

    """
    id_key, turn_key, prev_key = _members(ctx)
    conversation_id = baggage.get_baggage(id_key, ctx)
    raw_turn = baggage.get_baggage(turn_key, ctx)
    if not isinstance(conversation_id, str) or not _CONVERSATION_ID.fullmatch(
        conversation_id
    ):
        return None
    if not isinstance(raw_turn, str) or not _TURN_INDEX.fullmatch(raw_turn):
        return None
    prev_raw = baggage.get_baggage(prev_key, ctx)
    prev = _parse_traceparent(prev_raw) if isinstance(prev_raw, str) else None
    return ConversationContext(
        conversation_id=conversation_id, turn_index=int(raw_turn), prev=prev
    )


def stamp_conversation(span: Span, conv: ConversationContext) -> None:
    """Set ``conversation.id`` and ``turn.index`` on ``span`` (a turn's root span).

    Args:
        span: The turn's root span.
        conv: The conversation.

    """
    span.set_attribute(ATTR_CONVERSATION_ID, conv.conversation_id)
    span.set_attribute(ATTR_TURN_INDEX, conv.turn_index)


def conversation_links(conv: ConversationContext) -> list[Link]:
    """Return the span links for a turn's root span.

    One to the previous turn; none on the first.

    Args:
        conv: The conversation.

    Returns:
        The span links for a turn's root span: one to the previous turn.

    """
    return [] if conv.prev is None else [Link(conv.prev)]
