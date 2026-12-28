"""Unit tests for the conversation-threading primitives.

Baggage becomes span attributes and span links.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, call

import pytest
from opentelemetry import baggage
from opentelemetry.context import Context
from opentelemetry.trace import Link, SpanContext, TraceFlags

from techai_webutils.foundation.tracer.conversation import (
    BAGGAGE_CONVERSATION_ID,
    BAGGAGE_PREV_TRACEPARENT,
    BAGGAGE_TURN_INDEX,
    ConversationContext,
    conversation_links,
    extract_conversation,
    stamp_conversation,
)

_VECTORS = (
    Path(__file__).resolve().parents[4]
    / "testdata"
    / "tracer"
    / "conversation_vectors.json"
)
"""The baggage carriers the Go writer's suite reads too."""

_PREV = SpanContext(
    trace_id=0x4BF92F3577B34DA6A3CE929D0E0E4736,
    span_id=0x00F067AA0BA902B7,
    is_remote=True,
    trace_flags=TraceFlags(TraceFlags.SAMPLED),
)
_PREV_TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


def _ctx(members: dict[str, str]) -> Context:
    """Return a context carrying the given baggage members.

    Args:
        members: The baggage members, by member key.

    Returns:
        A context carrying the given baggage members.

    """
    ctx = Context()
    for key, value in members.items():
        ctx = baggage.set_baggage(key, value, context=ctx)
    return ctx


def test_root_span_stamped_with_conversation_id_and_turn_index() -> None:
    """Test that a turn's baggage round-trips onto the root span.

    It sets ``conversation.id`` and ``turn.index``.

    **Why this test is important:**
      - The trace explorer groups a conversation's turns by these two attributes; the edge
        sets them as baggage and every service's root span must carry them.

    **What it tests:**
      - ``extract_conversation`` reads ``conversation.id``, ``turn.index`` and
        ``turn.prev_traceparent`` into the exact ``ConversationContext``
      - ``stamp_conversation`` sets exactly ``conversation.id`` and ``turn.index`` (an
        int)
    """
    ctx = _ctx({
        BAGGAGE_CONVERSATION_ID: "conv_42",
        BAGGAGE_TURN_INDEX: "3",
        BAGGAGE_PREV_TRACEPARENT: _PREV_TRACEPARENT,
    })
    span = MagicMock()

    conv = extract_conversation(ctx)
    assert conv is not None
    stamp_conversation(span, conv)

    assert conv == ConversationContext(
        conversation_id="conv_42", turn_index=3, prev=_PREV
    )
    assert cast("object", cast("MagicMock", span.set_attribute).call_args_list) == [
        call("conversation.id", "conv_42"),
        call("turn.index", 3),
    ]


def test_turn_links_to_previous_turn() -> None:
    """Test that a later turn links to the previous turn's root span.

    Turn 0 links nothing.

    **Why this test is important:**
      - Each turn is its own trace; the span link is what lets an operator walk from one
        turn to the one before it.

    **What it tests:**
      - with a ``prev`` span context, exactly one ``Link`` to it
      - turn 0 (no ``prev``) yields no links
    """
    later = ConversationContext(conversation_id="c1", turn_index=1, prev=_PREV)
    first = ConversationContext(conversation_id="c1", turn_index=0, prev=None)

    links = conversation_links(later)

    assert len(links) == 1
    assert isinstance(links[0], Link)
    assert links[0].context == _PREV
    assert conversation_links(first) == []


def test_missing_conversation_context_degrades_to_unthreaded_trace() -> None:
    """Test that a request with no conversation baggage yields no conversation (no error).

    **Why this test is important:**
      - Non-conversational callers (health checks, batch jobs) must trace exactly as
        before.

    **What it tests:**
      - an empty context, and one missing ``turn.index``, both return ``None``
      - a malformed ``turn.prev_traceparent`` keeps the conversation and drops only the
        link
    """
    assert extract_conversation(Context()) is None
    assert extract_conversation(_ctx({BAGGAGE_CONVERSATION_ID: "c1"})) is None
    assert extract_conversation(
        _ctx({
            BAGGAGE_CONVERSATION_ID: "c1",
            BAGGAGE_TURN_INDEX: "2",
            BAGGAGE_PREV_TRACEPARENT: "not-a-traceparent",
        })
    ) == ConversationContext(conversation_id="c1", turn_index=2, prev=None)


def test_malformed_conversation_id_is_dropped() -> None:
    """Test that a bad conversation id or turn index drops the conversation.

    Ids must match ``^[A-Za-z0-9_-]{1,64}$``.

    **Why this test is important:**
      - Baggage is caller-controlled; an id carrying an e-mail or 10 KB of text must never
        reach span attributes (PII and cardinality).

    **What it tests:**
      - ids with a space, an ``@``, 65 characters, or empty, and turn indexes ``-1`` /
        ``x`` / a non-ASCII digit, each return ``None``
    """
    for bad_id in ("has space", "a@b.com", "x" * 65, ""):
        assert (
            extract_conversation(
                _ctx({BAGGAGE_CONVERSATION_ID: bad_id, BAGGAGE_TURN_INDEX: "1"})
            )
            is None
        )
    for bad_turn in ("-1", "x", "\u00b2"):
        assert (
            extract_conversation(
                _ctx({BAGGAGE_CONVERSATION_ID: "c1", BAGGAGE_TURN_INDEX: bad_turn})
            )
            is None
        )


def _traceparent(context: SpanContext) -> str:
    """Return the W3C ``traceparent`` of a span context.

    Args:
        context: The span context.

    Returns:
        ``00-<trace id>-<span id>-<flags>`` in lower-case hex.

    """
    flags = int(context.trace_flags)
    return f"00-{context.trace_id:032x}-{context.span_id:016x}-{flags:02x}"


def _vectors() -> list[dict[str, object]]:
    """Return the shared conversation vectors.

    Returns:
        Every row of ``testdata/tracer/conversation_vectors.json``.

    """
    return cast(
        "list[dict[str, object]]", json.loads(_VECTORS.read_text(encoding="utf-8"))
    )


def _vector_name(vector: dict[str, object]) -> str:
    """Return a vector's name, its test id.

    Args:
        vector: One vector row.

    Returns:
        The row's ``name``.

    """
    return cast("str", vector["name"])


@pytest.mark.parametrize("vector", _vectors(), ids=_vector_name)
def test_extract_conversation_matches_the_vectors(vector: dict[str, object]) -> None:
    """Test that the reader reads every shared carrier as the vectors say.

    **Why this test is important:**
      - The member names changed in this release and a writer still on the previous
        names may be running: the reader must thread both, prefer the new set when both
        are present, and never mix the two sets into one conversation.

    **What it tests:**
      - for each row of ``testdata/tracer/conversation_vectors.json`` (whose written
        rows the Go writer's suite checks), ``extract_conversation`` over the row's
        members returns the expected id, turn index and previous traceparent, or
        ``None`` when the row expects no conversation

    Args:
        vector: One vector row: its baggage ``members`` and the ``expect``-ed read.

    """
    members = cast("dict[str, str]", vector["members"])
    expect = cast("dict[str, object] | None", vector["expect"])

    got = extract_conversation(_ctx(members))

    if expect is None:
        assert got is None
        return
    assert got is not None
    assert got.conversation_id == expect["conversation_id"]
    assert got.turn_index == expect["turn_index"]
    prev = cast("str | None", expect["prev"])
    assert (None if got.prev is None else _traceparent(got.prev)) == prev
