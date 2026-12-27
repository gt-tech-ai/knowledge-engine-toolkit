"""Application errors over the shared error-code taxonomy.

``ErrorCode`` and its gRPC, HTTP and retry facts are rendered from
``taxonomy/error-codes.yaml`` into ``codes.py``, the same source as Go's
``go/core/apperr/codes.go``, so both languages classify every code alike.
"""

from typing import override

from techai_webutils.core.errors.codes import (
    GRPC_STATUS,
    HTTP_STATUS,
    PERMANENT,
    TRANSIENT,
    ErrorCode,
)

__all__ = [
    "AppError",
    "AppFileNotFoundError",
    "AppRuntimeError",
    "AppTimeoutError",
    "AppTypeError",
    "AppValueError",
    "ConflictError",
    "ErrorCode",
    "ForbiddenError",
    "IngestionError",
    "InternalError",
    "InvalidInputError",
    "NotFoundError",
    "QuotaExceededError",
    "RoutingRefusedError",
    "UnauthorizedError",
    "UnavailableError",
]

_GRPC_INTERNAL = 13
"""gRPC INTERNAL, the status of a code the taxonomy does not declare."""

_HTTP_INTERNAL = 500
"""HTTP 500, the status of a code the taxonomy does not declare."""


class AppError(Exception):
    """Base application error with structured error code and details."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        details: dict[str, str] | None = None,
        cause: Exception | None = None,
    ) -> None:
        """Initialize the error with a code, message, optional details and cause.

        Args:
            code: The error code; retryability and transport status derive from it.
            message: What went wrong, for logs; the transport edge sanitizes it before a
                client sees it.
            details: Structured context (ids, field names) attached to the error.
            cause: The exception this error wraps, if any.

        """
        super().__init__(message)
        self.code: ErrorCode = code
        self.message: str = message
        self.details: dict[str, str] = details or {}
        self.cause: Exception | None = cause

    @property
    def grpc_status(self) -> int:
        """The corresponding gRPC status code."""
        return GRPC_STATUS.get(self.code, _GRPC_INTERNAL)

    @property
    def http_status(self) -> int:
        """The corresponding HTTP status code."""
        return HTTP_STATUS.get(self.code, _HTTP_INTERNAL)

    @property
    def is_transient(self) -> bool:
        """Whether this error may succeed on retry."""
        return self.code in TRANSIENT

    @property
    def is_permanent(self) -> bool:
        """Whether this error will not succeed on retry."""
        return self.code in PERMANENT

    @override
    def __repr__(self) -> str:
        """Return an unambiguous representation including the code and message.

        Returns:
            An unambiguous representation including the code and message.

        """
        return f"AppError(code={self.code.value}, message={self.message!r})"


# Concrete error subclasses for convenience


class NotFoundError(AppError):
    """Resource not found."""

    def __init__(self, message: str, **kwargs: str) -> None:
        """Initialize with a message; extra keyword args become error details.

        Args:
            message: What was not found.
            **kwargs: Structured context, stored as the error's details.

        """
        super().__init__(ErrorCode.NOT_FOUND, message, details=kwargs)


class InvalidInputError(AppError):
    """Invalid input or validation failure."""

    def __init__(self, message: str, **kwargs: str) -> None:
        """Initialize with a message; extra keyword args become error details.

        Args:
            message: What about the input is invalid.
            **kwargs: Structured context, stored as the error's details.

        """
        super().__init__(ErrorCode.INVALID_INPUT, message, details=kwargs)


class UnauthorizedError(AppError):
    """Authentication required or token invalid."""

    def __init__(self, message: str = "authentication required") -> None:
        """Initialize with an optional message describing the auth failure.

        Args:
            message: Why authentication failed.

        """
        super().__init__(ErrorCode.UNAUTHORIZED, message)


class ForbiddenError(AppError):
    """Insufficient permissions."""

    def __init__(self, message: str = "insufficient permissions") -> None:
        """Initialize with an optional message describing the denied action.

        Args:
            message: Which action was denied.

        """
        super().__init__(ErrorCode.FORBIDDEN, message)


class ConflictError(AppError):
    """Resource conflict (duplicate, version mismatch, etc.)."""

    def __init__(self, message: str, **kwargs: str) -> None:
        """Initialize with a message; extra keyword args become error details.

        Args:
            message: What the request conflicts with.
            **kwargs: Structured context, stored as the error's details.

        """
        super().__init__(ErrorCode.CONFLICT, message, details=kwargs)


class InternalError(AppError):
    """Internal server error."""

    def __init__(
        self, message: str = "internal error", cause: Exception | None = None
    ) -> None:
        """Initialize with an optional message and underlying cause exception.

        Args:
            message: What failed inside the service.
            cause: The exception this error wraps, if any.

        """
        super().__init__(ErrorCode.INTERNAL, message, cause=cause)


class AppTimeoutError(AppError):
    """Operation timed out."""

    def __init__(self, message: str = "operation timed out") -> None:
        """Initialize with an optional message describing the timed-out operation.

        Args:
            message: Which operation timed out.

        """
        super().__init__(ErrorCode.TIMEOUT, message)


class UnavailableError(AppError):
    """Service unavailable."""

    def __init__(
        self,
        message: str = "service unavailable",
        *,
        details: dict[str, str] | None = None,
    ) -> None:
        """Initialize with an optional message describing the unavailable service.

        Args:
            message: Which dependency is unavailable.
            details: Structured context, such as the provider's retry pushback
                (``retry_after_ms``).

        """
        super().__init__(ErrorCode.UNAVAILABLE, message, details)


class ThrottledError(UnavailableError):
    """A provider refused for rate or capacity (an HTTP 429 or a rejected bulk item).

    Transient like any ``UNAVAILABLE``, so the resiliency stack retries it with backoff,
    and ``is_throttled`` recognizes it, so the metrics layer counts it as a throttle (the
    quota alerts' input). Raise it where the push-back arrives in a response body, not as
    an SDK error.
    """


class QuotaExceededError(AppError):
    """A quota or budget is spent for an organization (``RESOURCE_EXHAUSTED``).

    It is neither transient nor permanent, so the resiliency stack never retries it; the
    caller backs off until the quota window resets.
    """

    def __init__(
        self,
        message: str,
        *,
        org_id: str,
        reason: str,
        binding: str = "",
        resets_at: str = "",
    ) -> None:
        """Initialize with a message, the organization and a machine reason.

        The organization is the one whose quota is spent. ``binding`` and ``resets_at``
        are stored in ``details`` only when given, so a refusal that has neither (a
        per-workspace rate limit, which names no configured limit) keeps exactly its two
        keys.

        Args:
            message: What the caller tried to spend.
            org_id: The organization whose quota is exhausted.
            reason: Which limit was hit (for example a budget window).
            binding: The budget that refused, ``<level>:<id>:<period>``; empty when the
                refusal names none.
            resets_at: When the budget frees up (RFC 3339, UTC); empty when it has no
                reset (a rolling window frees spend day by day).

        """
        details = {"org_id": org_id, "reason": reason}
        details |= {
            key: value
            for key, value in (("binding", binding), ("resets_at", resets_at))
            if value
        }
        super().__init__(ErrorCode.RESOURCE_EXHAUSTED, message, details=details)


class RoutingRefusedError(AppError):
    """A routing policy left no model for a call (``FORBIDDEN``).

    It names the rule that removed the last candidate and the scope node that set it,
    so a caller can say which setting to change instead of a generic denial. Like any
    ``FORBIDDEN`` it is permanent: the same call is refused until the policy changes.
    """

    def __init__(
        self,
        message: str,
        *,
        rule: str,
        scope: str = "",
        facts: dict[str, str] | None = None,
    ) -> None:
        """Initialize with a message, the refusing rule and where it was set.

        ``details`` carries ``reason`` (the rule), ``scope`` when known, and each fact
        (for a cap: the estimate and the cap); an empty value is left out.

        Args:
            message: What was refused and why, for logs.
            rule: The rule that removed the last candidate (a ``RefusalRule`` value).
            scope: The scope node whose policy set that rule; empty when unknown.
            facts: Machine-readable figures behind the refusal (``estimated_cost_usd``,
                ``cap_usd``, ``latency_ms``, ``cap_ms``).

        """
        details = {"reason": str(rule)}
        details |= {
            key: value
            for key, value in (("scope", scope), *(facts or {}).items())
            if value
        }
        super().__init__(ErrorCode.FORBIDDEN, message, details=details)


class FailedPreconditionError(AppError):
    """The system's state cannot honour the request yet (``FAILED_PRECONDITION``).

    Not a malformed request: the same input succeeds once the state is right (a stale
    revision, an unsupported language, a population below a privacy floor). It is neither
    transient nor permanent, so the resiliency stack never retries it.
    """

    def __init__(self, message: str, **kwargs: str) -> None:
        """Initialize with a message; extra keyword args become error details.

        Args:
            message: Which precondition failed and what would satisfy it.
            **kwargs: Structured context, stored as the error's details.

        """
        super().__init__(ErrorCode.FAILED_PRECONDITION, message, details=kwargs)


# Coded errors named for the builtin they replace. They are not builtins: catch them by
# their coded base (``InvalidInputError``, ``InternalError``, ``NotFoundError``) or
# ``AppError``; a bare ``except ValueError`` no longer sees them.


class AppValueError(InvalidInputError):
    """An invalid value (``INVALID_INPUT``), raised where a ``ValueError`` would be.

    Raised for unknown ``Kind`` strings, out-of-range settings and malformed arguments.
    """


class AppTypeError(InvalidInputError):
    """An argument of the wrong type (``INVALID_INPUT``), in place of a ``TypeError``."""


class AppRuntimeError(InternalError):
    """A misuse of an object's lifecycle (``INTERNAL``), in place of a ``RuntimeError``.

    Raised, for example, when a client is used before its async context manager has opened
    it.
    """


class AppFileNotFoundError(NotFoundError):
    """A required file is missing (``NOT_FOUND``), in place of a ``FileNotFoundError``."""


# Ingestion-specific errors


class IngestionError(AppError):
    """Error during document ingestion."""

    def __init__(
        self,
        message: str,
        document_id: str | None = None,
        stage: str | None = None,
        cause: Exception | None = None,
    ) -> None:
        """Initialize with a message and optional document id, stage and cause.

        The ``document_id`` and ``stage`` values, when provided, are recorded
        in the error details to identify which document and pipeline stage
        failed.

        Args:
            message: What failed during ingestion.
            document_id: The document being ingested, when known.
            stage: The pipeline stage that failed, when known.
            cause: The exception this error wraps, if any.

        """
        details: dict[str, str] = {}
        if document_id:
            details["document_id"] = document_id
        if stage:
            details["stage"] = stage
        super().__init__(ErrorCode.INGESTION_ERROR, message, details=details, cause=cause)
