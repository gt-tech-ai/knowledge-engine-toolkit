"""The gRPC server's own interceptors around the controller tier.

Service auth and validation.

``service_auth`` authenticates the calling service (an ``Edge.authn`` interceptor, run
just before the tier's auth layer), and confines a ``ScopedToken`` caller to the methods
it names; ``ValidatingServerInterceptor`` checks the request with protovalidate (an
``Edge.inner`` interceptor, nearest the handler).
"""

from __future__ import annotations

import hmac
import importlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, NoReturn, cast, final, override

import grpc
from google.protobuf.message import Message

from techai_webutils.controllers.grpc.interceptors.behavior import rebuild
from techai_webutils.core.errors import AppValueError
from techai_webutils.foundation.logger import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from techai_webutils.controllers.grpc.interceptors.behavior import (
        Behavior,
        Context,
        Continuation,
    )

_logger = get_logger(__name__)

_BEARER_PREFIX = "Bearer "
"""The scheme prefix of an ``authorization: Bearer <token>`` metadata value."""


def split_tokens(expected_token: str) -> tuple[str, ...]:
    """Split a ``current[,previous]`` expected token into its tokens.

    Blank ones are dropped; the pair is a rotation window.

    Args:
        expected_token: The ``current[,previous]`` token.

    Returns:
        The non-blank tokens.

    """
    return tuple(token for part in expected_token.split(",") if (token := part.strip()))


@dataclass(frozen=True, slots=True)
class ScopedToken:
    """A calling service's token, admitted only to the RPC methods it names."""

    token: str
    """The caller's ``current[,previous]`` token."""
    methods: tuple[str, ...]
    """The full method names it may call (``/package.Service/Method``)."""


def service_auth(
    expected_token: str,
    *,
    allow_unauthenticated: bool = False,
    scoped: Sequence[ScopedToken] = (),
) -> list[grpc.aio.ServerInterceptor]:
    """Return the service-to-service token check.

    A caller without a valid bearer token is rejected UNAUTHENTICATED. ``expected_token``
    reaches every method; each ``scoped`` token reaches only its own methods, and calling
    any other is PERMISSION_DENIED, so a caller that needs one RPC never inherits the
    rest.

    Every token may carry a comma-separated ``current,previous`` pair so a rotation has a
    window in which both are accepted; tokens are compared in constant time. An
    ``expected_token`` with no non-blank entry raises ``AppValueError`` — a blank secret
    must never silently leave the service open — unless ``allow_unauthenticated`` (local
    dev), which returns no interceptor and logs a warning.

    Args:
        expected_token: The ``current[,previous]`` token admitted to every method.
        allow_unauthenticated: Whether an empty token lets every call through.
        scoped: The callers admitted only to the methods each names.

    Returns:
        The service-to-service token check.

    Raises:
        AppValueError: Service auth requires a non-empty service token (pass
            allow_unauthenticated=True for local dev); a scoped token must name a token
            and at least one method.

    """
    scopes = tuple(_scope(entry) for entry in scoped)
    tokens = split_tokens(expected_token)
    if tokens:
        return [ServiceAuthServerInterceptor(tokens, scopes)]
    if not allow_unauthenticated:
        msg = (
            "service auth requires a non-empty service token "
            "(pass allow_unauthenticated=True for local dev)"
        )
        raise AppValueError(msg)
    _logger.warning(
        "gRPC service auth bypassed (allow_unauthenticated): every caller is admitted"
    )
    return []


def _scope(entry: ScopedToken) -> tuple[tuple[str, ...], frozenset[str]]:
    """Return a scoped token's accepted tokens and methods, refusing an empty one.

    Args:
        entry: The scoped token.

    Returns:
        Its non-blank tokens and its methods.

    Raises:
        AppValueError: When it names no token or no method.

    """
    tokens = split_tokens(entry.token)
    if not tokens or not entry.methods:
        msg = "a scoped service token needs a non-empty token and at least one method"
        raise AppValueError(msg)
    return tokens, frozenset(entry.methods)


@final
class ServiceAuthServerInterceptor(grpc.aio.ServerInterceptor):
    """Rejects RPCs lacking a valid ``authorization: Bearer <token>`` (UNAUTHENTICATED).

    Authenticates the calling service so claim-based authorization can trust the metadata
    it forwards; the presented token is compared with every accepted one in constant time.
    A scoped token calling a method outside its scope is rejected PERMISSION_DENIED.
    """

    def __init__(
        self,
        tokens: tuple[str, ...],
        scopes: tuple[tuple[tuple[str, ...], frozenset[str]], ...] = (),
    ) -> None:
        """Bind the accepted tokens and the scoped ones.

        Args:
            tokens: The tokens admitted to every method.
            scopes: Each scoped caller's tokens and the methods they are admitted to.

        """
        self._accepted = tuple(token.encode() for token in tokens)
        self._scopes = tuple(
            (tuple(token.encode() for token in scoped), methods)
            for scoped, methods in scopes
        )

    def _verdict(self, header: str, method: str) -> grpc.StatusCode | None:
        """Return None when ``header`` may call ``method``, else the status to abort with.

        Args:
            header: The ``authorization`` header.
            method: The full method name called.

        Returns:
            None for an admitted call; PERMISSION_DENIED for a scoped token outside its
            methods; UNAUTHENTICATED for no or an unknown token.

        """
        if not header.startswith(_BEARER_PREFIX):
            return grpc.StatusCode.UNAUTHENTICATED
        presented = header.removeprefix(_BEARER_PREFIX).encode()
        # Compare against every accepted token (no short-circuit), so timing reveals no
        # match.
        matches = [hmac.compare_digest(presented, token) for token in self._accepted]
        if any(matches):
            return None
        scoped: list[frozenset[str]] = []
        for tokens, methods in self._scopes:
            scope_matches = [hmac.compare_digest(presented, token) for token in tokens]
            if any(scope_matches):
                scoped.append(methods)
        if not scoped:
            return grpc.StatusCode.UNAUTHENTICATED
        if any(method in methods for methods in scoped):
            return None
        return grpc.StatusCode.PERMISSION_DENIED

    @override
    async def intercept_service[TRequest, TResponse](
        self,
        continuation: Continuation[TRequest, TResponse],
        handler_call_details: grpc.HandlerCallDetails,
    ) -> grpc.RpcMethodHandler[TRequest, TResponse] | None:
        """Return the handler for an authorized caller.

        Otherwise one that aborts UNAUTHENTICATED, or PERMISSION_DENIED for a scoped
        caller outside its methods.

        Args:
            continuation: Resolves the call's handler.
            handler_call_details: The call's method and metadata.

        Returns:
            The handler for an authorized caller.

        """
        handler = await continuation(handler_call_details)
        if handler is None:
            return handler
        metadata = dict(handler_call_details.invocation_metadata or [])
        verdict = self._verdict(
            str(metadata.get("authorization", "")), handler_call_details.method
        )
        if verdict is None:
            return handler

        def wrap(_behavior: Behavior, *, streaming: bool) -> Behavior:
            """Replace a handler behavior with one that rejects the call.

            Args:
                _behavior: Unused: the call never reaches it.
                streaming: Whether the call streams; both shapes are rejected.

            Returns:
                The rejecting behavior.

            """
            del streaming

            async def deny(_request: object, context: Context) -> NoReturn:
                """Abort the call with the verdict's status; aborting ends it.

                Args:
                    _request: Unused.
                    context: The servicer context.

                """
                await context.abort(
                    verdict,
                    "invalid service token"
                    if verdict is grpc.StatusCode.UNAUTHENTICATED
                    else "service token not admitted to this method",
                )

            return deny

        return rebuild(handler, wrap)


class ValidatingServerInterceptor(grpc.aio.ServerInterceptor):
    """Runs the compiled protovalidate rules on the request.

    Parity with Go's ``ValidateInterceptor``.

    A rule violation aborts ``INVALID_ARGUMENT`` with the violation; a valid request is
    transparent. Only a single-message request is validated: a client-streaming request
    (an async iterator) passes through, since validating it would consume it before the
    handler could.
    """

    @override
    async def intercept_service[TRequest, TResponse](
        self,
        continuation: Continuation[TRequest, TResponse],
        handler_call_details: grpc.HandlerCallDetails,
    ) -> grpc.RpcMethodHandler[TRequest, TResponse] | None:
        """Wrap the handler so an invalid request aborts INVALID_ARGUMENT.

        Args:
            continuation: Resolves the call's handler.
            handler_call_details: The call's method and metadata.

        Returns:
            The handler to serve the call, or ``None`` when the method is unknown.

        """
        handler = await continuation(handler_call_details)
        if handler is None:
            return handler

        def wrap(behavior: Behavior, *, streaming: bool) -> Behavior:
            """Wrap one handler behavior in request validation.

            Args:
                behavior: The handler's behavior.
                streaming: Whether the call streams; the request is validated either way.

            Returns:
                The validating behavior.

            """
            del streaming

            async def validated(request: object, context: Context) -> object:
                """Validate the request, then run the handler.

                Args:
                    request: The request message.
                    context: The servicer context.

                Returns:
                    What the handler returns.

                """
                await _validate_request(request, context)
                return await behavior(request, context)

            return validated

        return rebuild(handler, wrap)


async def _validate_request(request: object, context: Context) -> None:
    """Validate a single-message request; abort INVALID_ARGUMENT on a violation.

    ``protovalidate`` is imported lazily, so a process serving no gRPC never loads the
    compiled extension. Only ``ValidationError`` is the client's fault; a rule-compilation
    or evaluation failure (a server-side bug) propagates to the recovery layer, which
    returns INTERNAL.

    Args:
        request: The request message.
        context: The servicer context.

    """
    if not isinstance(request, Message):
        return
    protovalidate = importlib.import_module("protovalidate")
    validate = cast("Callable[[object], None]", protovalidate.validate)
    validation_error = cast("type[Exception]", protovalidate.ValidationError)

    try:
        validate(request)
    except validation_error as exc:
        await context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"invalid request: {exc}")
