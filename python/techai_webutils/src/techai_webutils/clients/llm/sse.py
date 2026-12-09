"""Server-sent events for the HTTP LLM kinds: each ``data:`` payload, decoded.

The OpenAI chat-completions wire and Anthropic's Messages API both stream server-sent
events whose ``data:`` field is one JSON object. Only ``data:`` lines are read
(``event:``, ``id:`` and comment lines are skipped; each payload names its own type). The
stream ends at its close or at an OpenAI-style ``[DONE]`` payload.

A line that does not arrive within the stall timeout raises ``TIMEOUT``: the client's read
timeout bounds one socket read, but a server that keeps the connection open and sends
nothing must not hold a user's answer forever.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, cast

import httpx

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.foundation.resilience.http_boundary import httpx_error_to_app_error

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

_DATA = "data:"
"""The server-sent-event field that carries a payload."""

_DONE = "[DONE]"
"""The payload of an OpenAI stream's last event."""


async def sse_payloads(
    response: httpx.Response, *, stall_timeout: float, operation: str
) -> AsyncIterator[object]:
    """Decode each ``data:`` payload of ``response`` until ``[DONE]`` or the stream's end.

    Args:
        response: The streamed response.
        stall_timeout: The longest wait for one line, in seconds.
        operation: The call named in coded error messages.

    Yields:
        Each decoded payload.

    Raises:
        httpx_error_to_app_error: The coded error for a transport or decode failure.
        AppError: ``operation`` stream stalled for ``stall_timeout``s (``TIMEOUT``).

    """
    lines = response.aiter_lines()
    while True:
        try:
            async with asyncio.timeout(stall_timeout):
                line = await anext(lines)
        except StopAsyncIteration:
            return
        except TimeoutError as exc:
            msg = f"{operation} stream stalled for {stall_timeout:g}s"
            raise AppError(ErrorCode.TIMEOUT, msg, cause=exc) from exc
        except httpx.HTTPError as exc:
            raise httpx_error_to_app_error(exc, operation) from exc
        if not line.startswith(_DATA):
            continue
        data = line[len(_DATA) :].strip()
        if data == _DONE:
            return
        try:
            payload = cast("object", json.loads(data))
        except ValueError as exc:
            raise httpx_error_to_app_error(exc, operation) from exc
        yield payload
