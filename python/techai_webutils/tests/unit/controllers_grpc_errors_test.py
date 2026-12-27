"""Tests for domain error to gRPC status mapper."""

from __future__ import annotations

from typing import cast
from unittest.mock import MagicMock

import grpc
from google.rpc.error_details_pb2 import ErrorInfo
from google.rpc.status_pb2 import Status

from techai_webutils.controllers.grpc.errors import (
    QUOTA_ERROR_DOMAIN,
    ROUTING_ERROR_DOMAIN,
    STATUS_DETAILS_KEY,
    abort_with_error,
    status_trailers,
    to_grpc_status,
)
from techai_webutils.core.errors.errors import (
    AppError,
    AppTimeoutError,
    ConflictError,
    ErrorCode,
    ForbiddenError,
    InternalError,
    InvalidInputError,
    NotFoundError,
    QuotaExceededError,
    RoutingRefusedError,
    UnauthorizedError,
    UnavailableError,
)


class TestToGrpcStatus:
    """Test suite for to_grpc_status error mapping."""

    @staticmethod
    def test_not_found() -> None:
        """Test that a NotFoundError maps to gRPC NOT_FOUND with its message preserved.

        **Why this test is important:**
          - Clients branch on the gRPC status code to drive UX (e.g. show a 404 page vs
            retry)
          - A wrong code would mislead callers; a dropped message would hide actionable
            detail
          - NotFound is client-safe, so its message must pass through unredacted

        **What it tests:**
          - The status code is NOT_FOUND
          - The original "user not found" message is returned verbatim
        """
        code, msg = to_grpc_status(NotFoundError("user not found"))
        assert code == grpc.StatusCode.NOT_FOUND
        assert msg == "user not found"

    @staticmethod
    def test_invalid_input() -> None:
        """Test that an InvalidInputError maps to INVALID_ARGUMENT.

        Its message is preserved.

        **Why this test is important:**
          - Validation failures must reach the client as INVALID_ARGUMENT so they aren't
            retried as transient
          - The specific message ("bad email") is what tells the user how to fix their
            request
          - Confirms client-facing validation errors are surfaced, not hidden

        **What it tests:**
          - The status code is INVALID_ARGUMENT
          - The original "bad email" message is returned verbatim
        """
        code, msg = to_grpc_status(InvalidInputError("bad email"))
        assert code == grpc.StatusCode.INVALID_ARGUMENT
        assert msg == "bad email"

    @staticmethod
    def test_conflict() -> None:
        """Test that a ConflictError maps to ALREADY_EXISTS with its message preserved.

        **Why this test is important:**
          - Duplicate-resource conflicts must be distinguishable from generic failures by
            callers
          - ALREADY_EXISTS lets clients handle idempotency/uniqueness collisions correctly
          - The message conveys which resource collided, so it must not be redacted

        **What it tests:**
          - The status code is ALREADY_EXISTS
          - The original "duplicate" message is returned verbatim
        """
        code, msg = to_grpc_status(ConflictError("duplicate"))
        assert code == grpc.StatusCode.ALREADY_EXISTS
        assert msg == "duplicate"

    @staticmethod
    def test_unauthorized() -> None:
        """Test that an UnauthorizedError maps to gRPC UNAUTHENTICATED.

        **Why this test is important:**
          - Missing/invalid credentials must signal UNAUTHENTICATED so clients trigger
            re-auth
          - Confusing this with PERMISSION_DENIED would send users down the wrong recovery
            path
          - Correct auth-status mapping is core to the security contract

        **What it tests:**
          - The status code is UNAUTHENTICATED
        """
        code, _msg = to_grpc_status(UnauthorizedError())
        assert code == grpc.StatusCode.UNAUTHENTICATED

    @staticmethod
    def test_forbidden() -> None:
        """Test that a ForbiddenError maps to gRPC PERMISSION_DENIED.

        **Why this test is important:**
          - An authenticated-but-unauthorized request must report PERMISSION_DENIED, not
            UNAUTHENTICATED
          - Mapping it to a retryable or auth code would mishandle a genuine
            access-control denial
          - Correct authorization-status mapping protects the access-control model

        **What it tests:**
          - The status code is PERMISSION_DENIED
        """
        code, _msg = to_grpc_status(ForbiddenError())
        assert code == grpc.StatusCode.PERMISSION_DENIED

    @staticmethod
    def test_timeout() -> None:
        """Test that an AppTimeoutError maps to gRPC DEADLINE_EXCEEDED.

        **Why this test is important:**
          - Timeouts are transient, so clients/interceptors retry on DEADLINE_EXCEEDED
          - Mapping a timeout to a fatal code would prevent legitimate retries and hurt
            reliability
          - Confirms the transient classification is encoded in the wire status

        **What it tests:**
          - The status code is DEADLINE_EXCEEDED
        """
        code, _msg = to_grpc_status(AppTimeoutError())
        assert code == grpc.StatusCode.DEADLINE_EXCEEDED

    @staticmethod
    def test_unavailable() -> None:
        """Test that an UnavailableError maps to gRPC UNAVAILABLE.

        **Why this test is important:**
          - UNAVAILABLE is the canonical transient code that retry logic keys off of
          - A wrong mapping would either suppress retries or retry non-retryable failures
          - Confirms downstream-outage signaling reaches the caller correctly

        **What it tests:**
          - The status code is UNAVAILABLE
        """
        code, _msg = to_grpc_status(UnavailableError())
        assert code == grpc.StatusCode.UNAVAILABLE

    @staticmethod
    def test_internal_hides_message() -> None:
        """An InternalError reports a generic message while logging the real.

        One.

        **Why this test is important:**
          - Leaking internal error text to clients risks exposing secrets or
            implementation detail
          - Operators still need the real cause, so it must be logged rather than
            discarded
          - This redact-but-log behavior is the security boundary for server-side failures

        **What it tests:**
          - The status code is INTERNAL
          - The client-facing message is the generic "internal error" (real detail
            redacted)
          - The original "secret details" text is passed to the logger
        """
        logger = MagicMock()
        code, msg = to_grpc_status(InternalError("secret details"), logger)
        assert code == grpc.StatusCode.INTERNAL
        assert msg == "internal error"
        # Should have logged the real error
        assert any("secret details" in str(c) for c in logger.mock_calls)

    @staticmethod
    def test_unknown_exception_maps_to_internal() -> None:
        """Test that an unrecognized exception is treated as an internal error.

        **Why this test is important:**
          - Any non-AppError (e.g. a bare RuntimeError) must fail closed as INTERNAL,
            never leak through
          - The unhandled cause must still be logged so operators can diagnose the
            unexpected failure
          - Confirms the catch-all branch protects clients from raw, unexpected error text

        **What it tests:**
          - A RuntimeError maps to status INTERNAL with the generic "internal error"
            message
          - The original "crash" text is passed to the logger
        """
        logger = MagicMock()
        code, msg = to_grpc_status(RuntimeError("crash"), logger)
        assert code == grpc.StatusCode.INTERNAL
        assert msg == "internal error"
        assert any("crash" in str(c) for c in logger.mock_calls)

    @staticmethod
    def test_without_logger() -> None:
        """Test that mapping works when no logger is supplied.

        **Why this test is important:**
          - The logger argument is optional; call sites without one must not raise
          - The redaction guarantee must hold even when there is nowhere to log the cause
          - Confirms the mapper degrades gracefully rather than crashing on a missing
            dependency

        **What it tests:**
          - A RuntimeError with no logger still maps to INTERNAL with the generic
            "internal error" message
        """
        code, msg = to_grpc_status(RuntimeError("crash"))
        assert code == grpc.StatusCode.INTERNAL
        assert msg == "internal error"

    @staticmethod
    def test_canceled_returns_fixed_message() -> None:
        """Test that CANCELED maps to gRPC CANCELLED with a fixed, provider-free message.

        **Why this test is important:**
          - Go's Sanitize returns the fixed string "request canceled" for CodeCanceled
            precisely to strip any implementation detail; the Python mapper must do the
            same, not leak err.message
          - A cancellation often carries low-level context text that must not reach a
            client

        **What it tests:**
          - The status code is CANCELLED
          - The message is the fixed "request canceled", not the raw error text
        """
        code, msg = to_grpc_status(
            AppError(ErrorCode.CANCELED, "ctx deadline internal detail")
        )
        assert code == grpc.StatusCode.CANCELLED
        assert msg == "request canceled"

    @staticmethod
    def test_upstream_returns_fixed_message() -> None:
        """Test that UPSTREAM maps to gRPC UNAVAILABLE with a fixed message.

        The message names no provider.

        **Why this test is important:**
          - An upstream failure's raw text is provider output (SDK error, 5xx body) that
            must be stripped; Go's Sanitize returns the fixed "upstream service
            unavailable" for CodeUpstream
          - Leaking the raw upstream text would expose implementation detail to API
            consumers

        **What it tests:**
          - The status code is UNAVAILABLE
          - The message is the fixed "upstream service unavailable", not the raw provider
            text
        """
        code, msg = to_grpc_status(AppError(ErrorCode.UPSTREAM, "bedrock raw 500 body"))
        assert code == grpc.StatusCode.UNAVAILABLE
        assert msg == "upstream service unavailable"

    @staticmethod
    def test_resource_exhausted_returns_fixed_message() -> None:
        """Test that RESOURCE_EXHAUSTED maps to gRPC RESOURCE_EXHAUSTED.

        It carries Go's fixed message.

        **Why this test is important:**
          - A quota rejection's raw text can name the org or its budget; Go's Sanitize
            returns the fixed "resource exhausted" for CodeResourceExhausted, and both
            edges must agree

        **What it tests:**
          - The status code is RESOURCE_EXHAUSTED
          - The message is the fixed "resource exhausted", not the raw text
        """
        code, msg = to_grpc_status(
            AppError(ErrorCode.RESOURCE_EXHAUSTED, "org-1 spent 1000000 tokens")
        )
        assert code == grpc.StatusCode.RESOURCE_EXHAUSTED
        assert msg == "resource exhausted"

    @staticmethod
    def test_unknown_is_hidden_as_internal() -> None:
        """Test that UNKNOWN is reported as INTERNAL with the generic message.

        **Why this test is important:**
          - Go's Sanitize maps CodeUnknown to CodeInternal via its default, hiding the
            message
          - An unknown-coded error has no client-safe message, so its text must never be
            exposed

        **What it tests:**
          - The status code is INTERNAL
          - The message is the generic "internal error", not the raw text
        """
        code, msg = to_grpc_status(AppError(ErrorCode.UNKNOWN, "raw db text"))
        assert code == grpc.StatusCode.INTERNAL
        assert msg == "internal error"

    @staticmethod
    def test_ingestion_error_is_hidden_as_internal() -> None:
        """Test that INGESTION_ERROR is reported as INTERNAL with the generic message.

        **Why this test is important:**
          - Go's Sanitize has no dedicated case for CodeIngestion, so it rides the
            Internal default
          - Pipeline-failure text (parser stack traces, document internals) must not reach
            a client

        **What it tests:**
          - The status code is INTERNAL
          - The message is the generic "internal error", not the raw pipeline detail
        """
        code, msg = to_grpc_status(
            AppError(ErrorCode.INGESTION_ERROR, "parser stack trace")
        )
        assert code == grpc.StatusCode.INTERNAL
        assert msg == "internal error"

    @staticmethod
    def test_quality_failed_is_hidden_as_internal() -> None:
        """Test that QUALITY_FAILED is reported as INTERNAL with the generic message.

        **Why this test is important:**
          - Go's Sanitize has no dedicated case for CodeQualityFailed, so it rides the
            Internal default
          - Quality-gate internals must not be exposed to an API consumer

        **What it tests:**
          - The status code is INTERNAL
          - The message is the generic "internal error", not the raw gate detail
        """
        code, msg = to_grpc_status(
            AppError(ErrorCode.QUALITY_FAILED, "gate internal detail")
        )
        assert code == grpc.StatusCode.INTERNAL
        assert msg == "internal error"

    @staticmethod
    def test_both_grpc_maps_agree_for_every_code() -> None:
        """Test that the core and clients gRPC mappings agree.

        They return the same status for every ErrorCode.

        **Why this test is important:**
          - Two independent domain-to-gRPC maps exist (core ``AppError.grpc_status`` and
            this module's ``to_grpc_status``); if they disagree, a code's wire status
            depends on which path ran
          - Pinning agreement for every code stops the two maps from silently drifting
            apart

        **What it tests:**
          - For each ErrorCode, the integer from ``AppError.grpc_status`` equals the
            integer of the ``grpc.StatusCode`` returned by ``to_grpc_status``
        """
        for code in ErrorCode:
            core_int = AppError(code, "x").grpc_status
            clients_status, _ = to_grpc_status(AppError(code, "x"))
            assert core_int == int(clients_status.value[0]), (
                f"{code}: core gRPC {core_int} != clients gRPC "
                f"{int(clients_status.value[0])}"
            )


class TestAbortWithError:
    """``abort_with_error`` on a synchronous servicer context."""

    @staticmethod
    def test_a_quota_refusal_sets_its_reason_before_aborting() -> None:
        """A quota refusal's reason is set as trailing metadata, then the call aborts.

        **Why this test is important:**
          - The synchronous ``abort`` takes no trailing metadata, so the reason must be
            set on the context first or the caller never sees it.

        **What it tests:**
          - A ``QuotaExceededError`` sets one ``grpc-status-details-bin`` trailer whose
            ``ErrorInfo`` carries the reason and ``QUOTA_ERROR_DOMAIN``, then aborts
            RESOURCE_EXHAUSTED with the code's client-safe message, the same code and
            message the trailer's ``Status`` holds; a ``NotFoundError`` sets no trailer.
        """
        context = MagicMock(spec=grpc.ServicerContext)
        refusal = QuotaExceededError("spent", org_id="org-1", reason="budget_exhausted")

        abort_with_error(context, refusal)

        trailers = cast(
            "tuple[tuple[str, bytes], ...]",
            cast(
                "list[object]",
                cast(
                    "MagicMock",
                    cast("MagicMock", context.set_trailing_metadata).call_args,
                ).args,
            )[0],
        )
        assert [key for key, _ in trailers] == [STATUS_DETAILS_KEY]
        status = Status.FromString(trailers[0][1])
        info = ErrorInfo()
        assert status.details[0].Unpack(info)
        assert (info.reason, info.domain) == ("budget_exhausted", QUOTA_ERROR_DOMAIN)
        code, message = to_grpc_status(refusal)
        assert code == grpc.StatusCode.RESOURCE_EXHAUSTED
        assert (status.code, status.message) == (code.value[0], message)
        cast("MagicMock", cast("MagicMock", context.abort).assert_called_once_with)(
            code, message
        )

        plain = MagicMock(spec=grpc.ServicerContext)
        abort_with_error(plain, NotFoundError("thing", id="t-1"))
        cast(
            "MagicMock", cast("MagicMock", plain.set_trailing_metadata).assert_not_called
        )()


def test_status_trailers_carry_the_binding_and_reset_but_no_org_id() -> None:
    """Test that a budget refusal's ``ErrorInfo`` names the binding and the reset.

    **Why this test is important:**
      - The console tells a user which budget is spent and when it frees up from this
        trailer; the org id must stay out of it (a caller already knows its tenant, and
        a refusal must not leak ids across the edge).

    **What it tests:**
      - the decoded ``ErrorInfo`` keeps reason and domain and adds ``metadata`` with
        ``binding`` and ``resets_at`` only, never the org id
      - a refusal without a binding (the request-rate gate) has no metadata, as before
    """
    named = QuotaExceededError(
        "spent",
        org_id="org-1",
        reason="budget_exhausted",
        binding="team:t1:monthly",
        resets_at="2027-01-01T00:00:00Z",
    )
    plain = QuotaExceededError("slow", org_id="org-1", reason="quota_exceeded")

    def decode(error: QuotaExceededError) -> ErrorInfo:
        """Return the ``ErrorInfo`` ``status_trailers`` sets for ``error``.

        Args:
            error: The refusal.

        Returns:
            The decoded error info.

        """
        ((_, blob),) = status_trailers(error, grpc.StatusCode.RESOURCE_EXHAUSTED, "spent")
        status = Status.FromString(blob)
        info = ErrorInfo()
        assert status.details[0].Unpack(info)
        return info

    info = decode(named)
    assert (info.reason, info.domain) == ("budget_exhausted", QUOTA_ERROR_DOMAIN)
    assert dict(info.metadata) == {
        "binding": "team:t1:monthly",
        "resets_at": "2027-01-01T00:00:00Z",
    }
    assert dict(decode(plain).metadata) == {}


def test_status_trailers_carry_a_routing_refusals_rule_scope_and_figures() -> None:
    """Test that a routing refusal's ``ErrorInfo`` names its rule, scope and figures.

    **Why this test is important:**
      - A caller across the wire can only say which setting refused a call when the
        rule and the scope that set it travel with the status, not just ``FORBIDDEN``.

    **What it tests:**
      - the decoded ``ErrorInfo`` has reason ``cost_cap`` in ``ROUTING_ERROR_DOMAIN``
        and metadata ``scope``, ``estimated_cost_usd`` and ``cap_usd``
    """
    refusal = RoutingRefusedError(
        "over the cap",
        rule="cost_cap",
        scope="workspace",
        facts={"estimated_cost_usd": "0.0042", "cap_usd": "0.002"},
    )

    ((_, blob),) = status_trailers(
        refusal, grpc.StatusCode.PERMISSION_DENIED, "forbidden"
    )
    info = ErrorInfo()
    assert Status.FromString(blob).details[0].Unpack(info)

    assert (info.reason, info.domain) == ("cost_cap", ROUTING_ERROR_DOMAIN)
    assert dict(info.metadata) == {
        "scope": "workspace",
        "estimated_cost_usd": "0.0042",
        "cap_usd": "0.002",
    }
