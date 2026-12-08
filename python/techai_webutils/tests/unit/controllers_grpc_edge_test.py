"""Tests for the gRPC server's edge interceptors: service auth and request validation.

``protovalidate`` is mocked at the boundary: these tests cover the interceptors' control
flow, not the validation library, and must not import an app-specific generated proto.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock, patch

import grpc
import protovalidate
import pytest
from google.protobuf import empty_pb2

from techai_webutils.controllers.grpc.interceptors.edge import (
    ScopedToken,
    ServiceAuthServerInterceptor,
    ValidatingServerInterceptor,
    service_auth,
)
from techai_webutils.core.errors import AppValueError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_EXPECTED_AWAIT_COUNT = 2

_RUNNER_PAIR = "runner-new,runner-old"
"""A scoped caller's rotation pair."""

_BLANK = " "
"""A token with no non-blank entry."""


def _details(
    metadata: list[tuple[str, str]] | None = None, method: str = "/svc/M"
) -> grpc.HandlerCallDetails:
    """Handler-call-details carrying the RPC method and ``metadata``.

    Args:
        metadata: The call's metadata; ``None`` for none.
        method: The full RPC method name.

    Returns:
        The call details.

    """
    return MagicMock(method=method, invocation_metadata=metadata or [])


async def _abort_code(
    interceptor: grpc.aio.ServerInterceptor,
    handler: grpc.RpcMethodHandler[object, object],
    details: grpc.HandlerCallDetails,
) -> grpc.StatusCode | None:
    """Run one call through ``interceptor``; return the code it aborts with.

    Args:
        interceptor: The interceptor under test.
        handler: The real handler.
        details: The call's method and metadata.

    Returns:
        None when the call reaches ``handler``; else the status its substitute aborts
        with.

    """
    served = await interceptor.intercept_service(AsyncMock(return_value=handler), details)
    if served is handler:
        return None
    context = MagicMock()
    context.abort = AsyncMock()
    _ = await _unary(served)("req", context)
    call = cast("MagicMock", cast("AsyncMock", context.abort).await_args)
    return cast("grpc.StatusCode", cast("list[object]", call.args)[0])


def _unary(
    handler: grpc.RpcMethodHandler[object, object] | None,
) -> Callable[[object, object], Awaitable[object]]:
    """Return a handler's unary behavior; grpc's stubs type it as synchronous.

    Args:
        handler: Handles the call.

    Returns:
        A handler's unary behavior; grpc's stubs type it as synchronous.

    """
    assert handler is not None
    return cast("Callable[[object, object], Awaitable[object]]", handler.unary_unary)


class TestServiceAuth:
    """The service-to-service bearer-token check."""

    @staticmethod
    def _only(token: str) -> grpc.aio.ServerInterceptor:
        """Return the single interceptor ``service_auth(token)`` builds.

        Args:
            token: The only accepted token.

        Returns:
            The single interceptor ``service_auth(token)`` builds.

        """
        [interceptor] = service_auth(token)
        return interceptor

    @pytest.mark.asyncio
    async def test_allows_a_valid_token_and_rejects_a_wrong_one(self) -> None:
        """A matching bearer token reaches the handler.

        A wrong one aborts UNAUTHENTICATED.

        Why this test is important:
          - This is the security boundary: a rogue in-cluster caller forging identity
            metadata must be rejected before the handler runs.

        What it tests:
          - ``Bearer secret`` returns the real handler; ``Bearer wrong`` returns a
            substitute whose call aborts UNAUTHENTICATED.
        """
        interceptor = self._only("secret")
        handler = grpc.unary_unary_rpc_method_handler(AsyncMock(return_value="ok"))
        valid = _details([("authorization", "Bearer secret")])
        wrong = _details([("authorization", "Bearer wrong")])

        assert await interceptor.intercept_service(
            AsyncMock(return_value=handler), valid
        ) is (handler)
        denied = await interceptor.intercept_service(
            AsyncMock(return_value=handler), wrong
        )
        assert denied is not handler
        context = MagicMock()
        context.abort = AsyncMock()
        _ = await _unary(denied)("req", context)
        assert (
            cast(
                "list[object]",
                cast("MagicMock", cast("AsyncMock", context.abort).await_args).args,
            )[0]
            == grpc.StatusCode.UNAUTHENTICATED
        )

    @pytest.mark.asyncio
    async def test_accepts_both_tokens_of_a_rotation_pair(self) -> None:
        """A ``current,previous`` token admits both during a rotation window.

        Nothing else is admitted.

        Why this test is important:
          - Rotating the shared token without downtime needs both to pass for a while, as
            the Go validator allows; a blank entry must never become an accepted empty
            token.

        What it tests:
          - Both tokens pass; a wrong token, the whole comma string and no header are
            denied.
        """
        interceptor = self._only("new-token, old-token")
        handler = grpc.unary_unary_rpc_method_handler(AsyncMock())

        async def admitted(metadata: list[tuple[str, str]]) -> bool:
            """Report whether a call with ``metadata`` reaches the handler.

            Args:
                metadata: The call's metadata.

            Returns:
                Whether the call was admitted.

            """
            result = await interceptor.intercept_service(
                AsyncMock(return_value=handler), _details(metadata)
            )
            return result is handler

        assert await admitted([("authorization", "Bearer new-token")])
        assert await admitted([("authorization", "Bearer old-token")])
        assert not await admitted([("authorization", "Bearer wrong")])
        assert not await admitted([("authorization", "Bearer new-token, old-token")])
        assert not await admitted([])

    @staticmethod
    @pytest.mark.asyncio
    async def test_a_scoped_token_reaches_only_its_methods() -> None:
        """A scoped caller's token admits only the methods it is scoped to.

        Why this test is important:
          - A second caller that needs one RPC must not inherit every RPC the first caller
            may call: a service that trusts its request body (an org id, a clearance) for
            one caller would otherwise serve that body from any caller holding a token.

        What it tests:
          - The unscoped token reaches every method; the scoped token, or either half of
            its rotation pair, reaches its method and aborts PERMISSION_DENIED on any
            other; an unknown token still aborts UNAUTHENTICATED.
        """
        [interceptor] = service_auth(
            "api-token",
            scoped=(ScopedToken(token=_RUNNER_PAIR, methods=("/svc/Start",)),),
        )
        handler = grpc.unary_unary_rpc_method_handler(AsyncMock())

        def call(token: str, method: str) -> grpc.HandlerCallDetails:
            """Return call details carrying ``token`` as the bearer for ``method``.

            Args:
                token: The bearer token.
                method: The full gRPC method name.

            Returns:
                The call details.

            """
            return _details([("authorization", f"Bearer {token}")], method)

        assert (
            await _abort_code(interceptor, handler, call("api-token", "/svc/M")) is None
        )
        assert (
            await _abort_code(interceptor, handler, call("api-token", "/svc/Start"))
            is None
        )
        for runner in ("runner-new", "runner-old"):
            assert (
                await _abort_code(interceptor, handler, call(runner, "/svc/Start"))
                is None
            )
            assert (
                await _abort_code(interceptor, handler, call(runner, "/svc/M"))
                == grpc.StatusCode.PERMISSION_DENIED
            )
        assert (
            await _abort_code(interceptor, handler, call("wrong", "/svc/Start"))
            == grpc.StatusCode.UNAUTHENTICATED
        )

    @staticmethod
    def test_a_scoped_token_must_name_a_token_and_a_method() -> None:
        """A scoped token with no token or no method fails loud.

        Why this test is important:
          - A blank scoped secret must never become an accepted empty token, and a scope
            naming no method is a wiring mistake that would silently admit nothing.

        What it tests:
          - A blank token or an empty method list raises ``AppValueError``.
        """
        with pytest.raises(AppValueError):
            _ = service_auth(
                "api", scoped=(ScopedToken(token=_BLANK, methods=("/svc/M",)),)
            )
        with pytest.raises(AppValueError):
            _ = service_auth("api", scoped=(ScopedToken(token=_RUNNER_PAIR, methods=()),))

    def test_a_blank_token_fails_loud_unless_explicitly_bypassed(self) -> None:
        """A blank token never silently leaves the server open.

        Why this test is important:
          - A missing secret in a deployed environment used to drop the check; the bypass
            must be an explicit local-dev choice.

        What it tests:
          - ``""`` and ``" , "`` raise ``AppValueError``; with ``allow_unauthenticated``
            no interceptor is built.
        """
        assert isinstance(self._only("secret"), ServiceAuthServerInterceptor)
        for blank in ("", " , "):
            with pytest.raises(AppValueError, match="service token"):
                _ = service_auth(blank)
        assert service_auth("", allow_unauthenticated=True) == []

    @pytest.mark.asyncio
    async def test_an_unknown_method_is_left_for_grpc(self) -> None:
        """A method with no handler stays unhandled, so gRPC answers UNIMPLEMENTED.

        Why this test is important:
          - A deny handler for a missing method would hide the routing error behind
            UNAUTHENTICATED.

        What it tests:
          - intercept_service returns None when the continuation does.
        """
        result = await self._only("secret").intercept_service(
            AsyncMock(return_value=None), _details()
        )
        assert result is None


class TestValidatingServerInterceptor:
    """The protovalidate request check (Go ``ValidateInterceptor`` parity)."""

    @staticmethod
    async def _wrap(
        handler_fn: AsyncMock,
    ) -> Callable[[object, object], Awaitable[object]]:
        """Wrap a unary handler through the interceptor and return its behavior.

        Args:
            handler_fn: Handles the call.

        Returns:
            The wrapped behavior.

        """
        real = grpc.unary_unary_rpc_method_handler(handler_fn)
        wrapped = await ValidatingServerInterceptor().intercept_service(
            AsyncMock(return_value=real), _details()
        )
        return _unary(wrapped)

    @pytest.mark.asyncio
    async def test_rejects_an_invalid_request(self) -> None:
        """A request violating a rule aborts INVALID_ARGUMENT before the handler runs.

        Why this test is important:
          - An inbound proto that breaks a rule must be rejected with a coded status.

        What it tests:
          - On ``ValidationError`` the call aborts INVALID_ARGUMENT and the handler is not
            run.
        """
        handler_fn = AsyncMock(return_value="ok")
        wrapped = await self._wrap(handler_fn)
        context = MagicMock()
        context.abort = AsyncMock(side_effect=grpc.aio.AbortError("aborted"))
        violation = protovalidate.ValidationError("query is required", [])

        with (
            patch.object(protovalidate, "validate", side_effect=violation),
            pytest.raises(grpc.aio.AbortError),
        ):
            _ = await wrapped(empty_pb2.Empty(), context)

        assert (
            cast(
                "list[object]",
                cast("MagicMock", cast("AsyncMock", context.abort).await_args).args,
            )[0]
            == grpc.StatusCode.INVALID_ARGUMENT
        )
        handler_fn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_passes_a_valid_or_non_message_request(self) -> None:
        """A valid request, or a non-proto one, reaches the handler unchanged.

        A client stream is non-proto.

        Why this test is important:
          - Validation must not perturb valid traffic, and validating a client stream
            would consume it before the handler could.

        What it tests:
          - A valid message runs the handler; a non-message request is not validated at
            all.
        """
        handler_fn = AsyncMock(return_value="ok")
        wrapped = await self._wrap(handler_fn)
        context = MagicMock()

        with patch.object(protovalidate, "validate", return_value=None) as validate:
            assert await wrapped(empty_pb2.Empty(), context) == "ok"
            assert await wrapped("not-a-proto", context) == "ok"

        validate.assert_called_once()
        assert handler_fn.await_count == _EXPECTED_AWAIT_COUNT

    @staticmethod
    @pytest.mark.asyncio
    async def test_an_unknown_method_is_left_for_grpc() -> None:
        """A method with no handler stays unhandled.

        Why this test is important:
          - Wrapping a missing handler would crash instead of answering UNIMPLEMENTED.

        What it tests:
          - intercept_service returns None when the continuation does.
        """
        result = await ValidatingServerInterceptor().intercept_service(
            AsyncMock(return_value=None), _details()
        )
        assert result is None
