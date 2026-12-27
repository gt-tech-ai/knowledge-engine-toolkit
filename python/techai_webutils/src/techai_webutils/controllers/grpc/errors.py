"""Domain error to gRPC status code mapper.

Maps ``AppError`` codes to gRPC status codes and client-safe messages from the error-code
taxonomy (``core/errors/codes.py``), the same source as Go's ``clients/rpc/wire``. A quota
refusal also carries its machine reason as a standard ``google.rpc.ErrorInfo`` in the
status details (``status_trailers``), which every gRPC language reads natively (Go
``status.FromError(err).Details()``); so does a routing refusal, under its own domain.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import grpc
from google.protobuf.any_pb2 import Any as AnyProto
from google.rpc.error_details_pb2 import ErrorInfo
from google.rpc.status_pb2 import Status

from techai_webutils.core.errors.codes import (
    FIXED_CLIENT_MESSAGE,
    GRPC_STATUS,
    LOG_LEVEL,
    SAFE_MESSAGE,
)
from techai_webutils.core.errors.errors import (
    AppError,
    ErrorCode,
    QuotaExceededError,
    RoutingRefusedError,
)

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.logger import Logger

_STATUS_BY_NUMBER: dict[int, grpc.StatusCode] = {s.value[0]: s for s in grpc.StatusCode}
"""Every gRPC status code by its number."""

_CODE_MAP: dict[ErrorCode, grpc.StatusCode] = {
    code: _STATUS_BY_NUMBER[number] for code, number in GRPC_STATUS.items()
}
"""Maps each domain ``ErrorCode`` to the gRPC status code returned to clients.

The taxonomy's ``GRPC_STATUS`` (``core/errors/codes.py``), the same source as Go's
``wire.Code``; a code it does not declare rides the INTERNAL default in
``to_grpc_status``. """

_ERROR_LEVEL = 40
"""``logging.ERROR``: the level of a status no taxonomy code declares (UNKNOWN,
UNIMPLEMENTED, DATA_LOSS, …), which only a server fault produces."""


def _levels_by_status() -> dict[grpc.StatusCode, int]:
    """Return each declared status's log level, derived from the taxonomy.

    Returns:
        The most severe ``LOG_LEVEL`` among the codes that map to each status, so a status
        a server fault shares with a refusal still logs as the fault.

    """
    levels: dict[grpc.StatusCode, int] = {}
    for code, number in GRPC_STATUS.items():
        status = _STATUS_BY_NUMBER[number]
        levels[status] = max(levels.get(status, 0), LOG_LEVEL[code])
    return levels


_LEVEL_BY_STATUS: dict[grpc.StatusCode, int] = _levels_by_status()
"""Each declared status's log level (``_levels_by_status``)."""


def log_level_of_status(status: grpc.StatusCode) -> int:
    """Return the level a failed RPC with ``status`` is logged at.

    The taxonomy decides it (``LOG_LEVEL`` through ``GRPC_STATUS``), the rule Go's Connect
    access log follows (``apperr.LogLevel``): an expected refusal (RESOURCE_EXHAUSTED,
    NOT_FOUND, FAILED_PRECONDITION, …) is INFO, an authentication or authorization refusal
    WARNING, and a server fault ERROR.

    Args:
        status: The status the call ended with.

    Returns:
        A ``logging`` level number.

    """
    return _LEVEL_BY_STATUS.get(status, _ERROR_LEVEL)


_FIXED_CLIENT_MESSAGE: dict[ErrorCode, str] = {
    code: SAFE_MESSAGE[code] for code in FIXED_CLIENT_MESSAGE
}
"""Codes whose client-facing message is a fixed string rather than the raw error text.

The taxonomy's ``fixed_client_message`` codes, each answered with its ``SAFE_MESSAGE``:
the fixed string strips any provider or implementation detail that must never reach a
client (the raw text is still recorded server-side). """


QUOTA_ERROR_DOMAIN = "quota.knowledge-engine"
"""The ``ErrorInfo.domain`` of a quota refusal's details: the reason codes it carries
(``budget_exhausted``, ``quota_exceeded``, ``rate_limited``, …) are the engine's."""

ROUTING_ERROR_DOMAIN = "routing.knowledge-engine"
"""The ``ErrorInfo.domain`` of a routing refusal's details: its reason is the rule that
removed the last model (``RefusalRule``), its metadata the ``scope`` that set it and the
figures behind a cap (``estimated_cost_usd``, ``cap_usd``, ``latency_ms``, ``cap_ms``)."""

STATUS_DETAILS_KEY = "grpc-status-details-bin"
"""The trailing-metadata key gRPC carries a serialized ``google.rpc.Status`` under."""


def status_trailers(
    err: Exception, code: grpc.StatusCode, message: str
) -> tuple[tuple[str, bytes], ...]:
    """Return the trailing metadata that carries ``err``'s machine reason, if it has one.

    A ``QuotaExceededError`` becomes one ``google.rpc.Status`` (``code`` and ``message``,
    which must match the call's own status, or a Go caller rejects the details) holding
    an ``ErrorInfo{reason, domain=QUOTA_ERROR_DOMAIN}``. The reason is a machine code
    already safe for the caller, and a budget refusal adds the ``binding`` that refused
    and its ``resets_at`` to ``ErrorInfo.metadata`` when it has them; no other detail (the
    org id) is sent. A ``RoutingRefusedError`` carries ``ErrorInfo{reason=<rule>,
    domain=ROUTING_ERROR_DOMAIN}`` with its scope and cap figures as metadata. Any other
    error carries nothing.

    Args:
        err: The handler's exception.
        code: The status code the call aborts with.
        message: The status message the call aborts with.

    Returns:
        ``((STATUS_DETAILS_KEY, <serialized Status>),)``, or ``()``.

    """
    if isinstance(err, QuotaExceededError):
        domain, keys = QUOTA_ERROR_DOMAIN, ("binding", "resets_at")
    elif isinstance(err, RoutingRefusedError):
        domain = ROUTING_ERROR_DOMAIN
        keys = tuple(key for key in err.details if key != "reason")
    else:
        return ()
    info = ErrorInfo(reason=str(err.details.get("reason", "")), domain=domain)
    for key in keys:
        if value := err.details.get(key):
            info.metadata[key] = str(value)
    packed = AnyProto()
    _ = packed.Pack(info)
    status = Status(code=code.value[0], message=message, details=[packed])
    return ((STATUS_DETAILS_KEY, status.SerializeToString()),)


def safe_status(err: AppError) -> tuple[grpc.StatusCode, str]:
    """Return the status of ``err``'s code carrying only that code's client-safe message.

    A rejection the controller tier made (a denial, a rate limit, a timeout) answers with
    this, so its own text never reaches the caller (Go ``wire.SanitizeGRPC``).

    Args:
        err: The coded error.

    Returns:
        The status of ``err``'s code carrying only that code's client-safe message.

    """
    code = _CODE_MAP.get(err.code, grpc.StatusCode.INTERNAL)
    return code, SAFE_MESSAGE.get(err.code, "internal error")


def to_grpc_status(
    err: Exception, logger: Logger | None = None
) -> tuple[grpc.StatusCode, str]:
    """Map an exception to a gRPC status code and client-safe message.

    Args:
        err: The exception to map.
        logger: Optional logger for recording internal errors.

    Returns:
        Tuple of (grpc.StatusCode, message).

    """
    if isinstance(err, AppError):
        code = _CODE_MAP.get(err.code, grpc.StatusCode.INTERNAL)
        # For internal errors, hide the real message from clients
        if code == grpc.StatusCode.INTERNAL:
            if logger is not None:
                logger.error("internal error", error=str(err))
            return code, "internal error"
        # Codes that strip provider text return a fixed client-safe message (Go Sanitize
        # parity).
        fixed = _FIXED_CLIENT_MESSAGE.get(err.code)
        if fixed is not None:
            return code, fixed
        return code, err.message

    # Unknown exception — always internal
    if logger is not None:
        logger.error("unhandled error", error=str(err), type=type(err).__name__)
    return grpc.StatusCode.INTERNAL, "internal error"


def abort_with_error(
    context: grpc.ServicerContext,
    err: Exception,
    logger: Logger | None = None,
) -> None:
    """Set gRPC error status on the servicer context and abort.

    Convenience wrapper combining ``to_grpc_status`` with ``context.abort``; a quota
    refusal's reason rides the trailing metadata (``status_trailers``).

    Args:
        context: The servicer context.
        err: The handler's exception.
        logger: Logs an uncoded error; ``None`` logs nothing.

    """
    code, message = to_grpc_status(err, logger)
    trailers = status_trailers(err, code, message)
    if trailers:
        context.set_trailing_metadata(trailers)
    context.abort(code, message)
