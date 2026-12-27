"""Carries the trace across a message broker.

It mirrors Go's ``foundation/tracer`` ``Inject`` / ``Extract``.

A publisher writes the current context (traceparent, tracestate, baggage) into a message's
string metadata with ``inject``; the consumer runs its handler inside
``continued(metadata)``, so the handler's spans continue the publisher's trace.
``current_trace_id`` names the trace a record is written in, so the record links to it.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from opentelemetry import context as otel_context
from opentelemetry import propagate, trace

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, MutableMapping


def current_trace_id() -> str:
    """Return the current span's trace id as 32 hex digits, or ``""`` outside a span.

    Returns:
        The current span's trace id (hex), or ``""`` outside a recorded span.

    """
    ctx = trace.get_current_span().get_span_context()
    return f"{ctx.trace_id:032x}" if ctx.is_valid else ""


def inject(carrier: MutableMapping[str, str]) -> None:
    """Write the current propagated context into ``carrier`` (nothing when there is none).

    Args:
        carrier: Receives the propagation headers.

    """
    propagate.inject(carrier)


@contextmanager
def continued(carrier: Mapping[str, str] | None) -> Generator[None]:
    """Run the block in the context ``inject`` wrote into ``carrier``.

    An empty or absent carrier leaves the current context unchanged.

    Args:
        carrier: The headers ``inject`` wrote; ``None`` runs in the current context.

    Yields:
        Nothing; the block runs in the restored context.

    """
    if not carrier:
        yield
        return
    token = otel_context.attach(propagate.extract(carrier))
    try:
        yield
    finally:
        otel_context.detach(token)
