"""Unit tests for ``EvalSamplingProxy``'s per-call sample rate (``rate=``).

Why this test is important:
    The rate is how an operator turns online evals down or off without a deploy. It is
    read on the request path, so a provider that fails or returns nonsense must sample
    nothing and never fail or delay the answer, and the fixed ``sample_rate`` must keep
    working for every caller that sets no provider.

What it tests:
    The rate read per call with the call's arguments, an out-of-range rate clamped, a
    raising, NaN or infinite rate failing closed and counted (logged once per streak),
    the fixed rate as the default, and options carrying both sources refused.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, NoReturn, cast
from unittest.mock import MagicMock, create_autospec

import pytest

from techai_webutils.clients.decorators import eval_sampling
from techai_webutils.clients.decorators.eval_sampling import (
    EvalSamplingOptions,
    fixed_sample_rate,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.grader import Grader
from techai_webutils.core.interfaces.online_eval import OnlineEvalSink
from tests.eval_sampling_rig import ANSWER, Rig, capture_call

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.online_eval import SampleRateProvider

_TWO = 2
"""The number of rate errors or warnings a two-failure test sees."""

_THREE = 3
"""The number of answers the fail, succeed, fail test asks for."""


_RATE_ERRORS = "eval_online_rate_errors_total"
"""The counter of rate reads that failed and sampled nothing."""


def _rate_errors(rig: Rig) -> int:
    """Return how many failed rate reads ``rig`` counted.

    Args:
        rig: The rig whose metrics are read.

    Returns:
        The ``eval_online_rate_errors_total`` increments; 0 when never registered.

    """
    counter = rig.counters.get(_RATE_ERRORS)
    return 0 if counter is None else cast("MagicMock", counter.inc).call_count


@pytest.mark.asyncio
async def test_the_rate_is_read_per_call() -> None:
    """The proxy asks the rate provider on every call, with that call's arguments.

    Why this test is important:
        Turning online evals off must take effect on the next answer, not the next
        deploy; a rate read once at build time would need a redeploy.

    What it tests:
        A provider returning 0.0 then 1.0 (draw 0.5) schedules no grade for the first
        call and one for the second, and it saw each call's arguments.
    """
    seen: list[tuple[tuple[object, ...], dict[str, object]]] = []
    rates = iter((0.0, 1.0))

    def provider(args: tuple[object, ...], kwargs: dict[str, object]) -> float:
        """Return the next rate and remember the call.

        Args:
            args: The call's positional arguments.
            kwargs: The call's keyword arguments.

        Returns:
            The next rate.

        """
        seen.append((args, kwargs))
        return next(rates)

    rig = Rig(rate_provider=provider)

    _ = await rig.answer("first?")
    await rig.proxy.drain()
    assert rig.grade_call.await_count == 0
    _ = await rig.answer("second?")
    await rig.proxy.drain()

    assert rig.grade_call.await_count == 1
    assert seen == [(("first?",), {}), (("second?",), {})]


@pytest.mark.asyncio
@pytest.mark.parametrize(("rate", "draw", "graded"), [(1.7, 0.99, 1), (-0.3, 0.0, 0)])
async def test_a_rate_outside_the_unit_interval_is_clamped(
    rate: float, draw: float, graded: int
) -> None:
    """A provider's rate outside ``[0, 1]`` is clamped, never trusted.

    Why this test is important:
        The rate comes from a runtime setting; a value above 1 or below 0 must still
        mean "everything" or "nothing", not an error on the request path.

    What it tests:
        1.7 samples at a draw of 0.99; -0.3 never samples, even at a draw of 0.

    Args:
        rate: The provider's rate.
        draw: The random draw.
        graded: How many grades must run.

    """
    rig = Rig(rate_provider=lambda _args, _kwargs: rate, draw=draw)

    _ = await rig.answer()
    await rig.proxy.drain()

    assert rig.grade_call.await_count == graded


def _raise_unavailable(_args: tuple[object, ...], _kwargs: dict[str, object]) -> NoReturn:
    """Raise a coded failure, as a settings read that lost its backend would.

    Args:
        _args: The call's positional arguments (unused).
        _kwargs: The call's keyword arguments (unused).

    Raises:
        AppError: ``UNAVAILABLE``, always.

    """
    raise AppError(ErrorCode.UNAVAILABLE, "settings down")


def _raise_runtime(_args: tuple[object, ...], _kwargs: dict[str, object]) -> NoReturn:
    """Raise an uncoded failure.

    Args:
        _args: The call's positional arguments (unused).
        _kwargs: The call's keyword arguments (unused).

    Raises:
        RuntimeError: Always.

    """
    msg = "bug"
    raise RuntimeError(msg)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "logged"),
    [
        (_raise_unavailable, {"error_code": "UNAVAILABLE", "exc_info": True}),
        (_raise_runtime, {"error_code": "INTERNAL", "exc_info": True}),
        (lambda _args, _kwargs: math.nan, {"error_code": "INVALID_INPUT"}),
        (lambda _args, _kwargs: math.inf, {"error_code": "INVALID_INPUT"}),
    ],
)
async def test_a_failing_rate_provider_fails_closed_and_is_counted(
    monkeypatch: pytest.MonkeyPatch,
    provider: SampleRateProvider,
    logged: dict[str, object],
) -> None:
    """A rate provider that fails samples nothing, and the failure is counted.

    Why this test is important:
        The rate read is on the request path: it must never fail an answer, and a broken
        provider at full load must not flood the log.

    What it tests:
        A provider raising a coded error, raising an uncoded one, or returning NaN or an
        infinity schedules no grade, returns the answer unchanged and counts
        ``eval_online_rate_errors_total`` once per call; one warning
        ``online eval rate failed`` names the code (with the traceback when the
        provider raised), and a second failure logs nothing more until a read succeeds.

    Args:
        monkeypatch: Swaps the module's logger factory for a mock before the proxy is
            built.
        provider: The failing rate provider.
        logged: The fields the warning carries: its code, and ``exc_info`` when the
            provider raised.

    """
    logger = MagicMock()
    monkeypatch.setattr(eval_sampling, "get_logger", lambda _name: logger)
    rig = Rig(rate_provider=provider)

    assert await rig.answer() == ANSWER
    assert await rig.answer() == ANSWER
    await rig.proxy.drain()

    assert rig.grade_call.await_count == 0
    assert _rate_errors(rig) == _TWO
    cast("MagicMock", logger.warning).assert_called_once_with(
        "online eval rate failed", **logged
    )


@pytest.mark.asyncio
async def test_the_rate_warning_logs_again_after_a_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure after a successful read is logged again.

    Why this test is important:
        Logging only the first failure of a streak must not silence a provider that
        recovers and then breaks again.

    What it tests:
        fail, succeed, fail logs two warnings and counts two errors.

    Args:
        monkeypatch: Swaps the module's logger factory for a mock before the proxy is
            built.

    """
    logger = MagicMock()
    monkeypatch.setattr(eval_sampling, "get_logger", lambda _name: logger)
    rates = iter((math.nan, 0.0, math.nan))
    rig = Rig(rate_provider=lambda _args, _kwargs: next(rates))

    for _ in range(_THREE):
        _ = await rig.answer()

    assert _rate_errors(rig) == _TWO
    assert cast("MagicMock", logger.warning).call_count == _TWO


@pytest.mark.asyncio
async def test_a_fixed_rate_stays_the_default() -> None:
    """Without a provider the fixed rate behaves as before.

    Why this test is important:
        Every composition root built before the provider existed sets only
        ``sample_rate``; it must keep the zero-cost passthrough and its sampling.

    What it tests:
        ``sample_rate`` 0.0 with no provider hands back the inner method itself; 0.5 at
        a draw of 0.5 samples nothing and at a draw of 0.4 samples one.
    """
    off = Rig(rate=0.0)
    assert off.workflow.answer is off.answer_call

    half = Rig(rate=0.5)
    _ = await half.answer()
    lower = Rig(rate=0.5, draw=0.4)
    _ = await lower.answer()
    await half.proxy.drain()
    await lower.proxy.drain()

    assert (half.grade_call.await_count, lower.grade_call.await_count) == (0, 1)


def test_a_provider_and_a_nonzero_sample_rate_are_refused() -> None:
    """Options carrying both a rate provider and a fixed rate are refused.

    Why this test is important:
        Two sources for one rate would leave the operator unsure which one is live.

    What it tests:
        ``sample_rate`` 0.5 with a provider raises ``INVALID_INPUT``; a provider with
        ``sample_rate`` 0.0 builds; ``fixed_sample_rate`` refuses a rate outside
        ``[0, 1]`` and returns its rate whatever the call.
    """
    grader = cast("Grader", create_autospec(Grader, instance=True))
    sink = cast("OnlineEvalSink", create_autospec(OnlineEvalSink, instance=True))

    with pytest.raises(AppError) as exc:
        _ = EvalSamplingOptions(
            grader=grader,
            sink=sink,
            capture=capture_call,
            sample_rate=0.5,
            rate=lambda _args, _kwargs: 1.0,
        )
    assert exc.value.code is ErrorCode.INVALID_INPUT

    _ = EvalSamplingOptions(
        grader=grader, sink=sink, capture=capture_call, rate=lambda _args, _kwargs: 1.0
    )
    with pytest.raises(AppError) as fixed:
        _ = fixed_sample_rate(1.5)
    assert fixed.value.code is ErrorCode.INVALID_INPUT
    assert fixed_sample_rate(0.25)(("q",), {}) == pytest.approx(0.25)
