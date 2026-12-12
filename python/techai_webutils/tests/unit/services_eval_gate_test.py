"""Unit tests for the ``EvalGate`` promotion seam and its config-selected factory.

The offline run and the online pass-rate source are the gate's external collaborators
(an eval run, an analytics read) and are mocked; the gates and the factory are real.
"""

from __future__ import annotations

from datetime import timedelta
from types import MappingProxyType
from unittest.mock import AsyncMock, MagicMock

import pytest

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.eval_gate import (
    EvalGate,
    GateDecision,
    OnlinePassRateSource,
)
from techai_webutils.core.interfaces.evaluator import EvalReport
from techai_webutils.services.eval_gate import (
    EvalGateConfig,
    EvalGateKind,
    eval_gate_from_config,
)

_CANDIDATE = "prompt:generate@3f2a9c1b7d4e"
"""An opaque promotion subject."""

_THRESHOLD = 0.8
"""The pass rate the threshold gate is configured to require."""

_WINDOW_S = 900.0
"""The canary window the threshold gate reads, in seconds."""

_PASSING = 0.9
"""A pass rate above the threshold."""

_FAILING = 0.6
"""A pass rate below the threshold."""


def _report(pass_rate: float | None, regressions: tuple[str, ...] = ()) -> EvalReport:
    """Return an offline report with ``pass_rate`` and ``regressions``.

    Args:
        pass_rate: The run's pass rate; ``None`` when no case was graded.
        regressions: Ids of cases that regressed against the baseline.

    Returns:
        The report.

    """
    return EvalReport(
        dataset_version="golden-v1",
        pass_rate=pass_rate,
        mean_score=pass_rate,
        per_grader=MappingProxyType({}),
        regressions=regressions,
    )


def _gate(offline: AsyncMock, online_rate: AsyncMock) -> EvalGate:
    """Build the threshold gate over the mocked offline run and online read.

    Args:
        offline: The mocked offline run.
        online_rate: The mocked ``pass_rate`` read.

    Returns:
        The gate.

    """
    online = MagicMock(spec=OnlinePassRateSource)
    online.pass_rate = online_rate
    return eval_gate_from_config(
        EvalGateConfig(
            kind=EvalGateKind.THRESHOLD,
            threshold=_THRESHOLD,
            canary_window_s=_WINDOW_S,
        ),
        offline=offline,
        online=online,
    )


@pytest.mark.asyncio
async def test_stub_gate_passes_without_evaluating() -> None:
    """The default gate passes every candidate and says no eval ran.

    Why this test is important:
        Wiring the gate into a promotion flow before a baseline and a canary window
        exist must change nothing, and the audit trail must show nothing was evaluated.

    What it tests:
        - The default config builds a gate whose decision passes, carries no pass rates,
          reports the configured threshold, and names the stub in its reason.
    """
    gate = eval_gate_from_config(EvalGateConfig())

    decision = await gate.check(_CANDIDATE)

    assert decision == GateDecision(
        passed=True,
        offline_pass_rate=None,
        online_pass_rate=None,
        threshold=EvalGateConfig().threshold,
        reason="no baseline: the stub gate passes every candidate",
    )


@pytest.mark.asyncio
async def test_threshold_gate_passes_when_both_checks_reach_the_threshold() -> None:
    """A candidate above the threshold offline and online is promoted.

    Why this test is important:
        The gate must read the candidate's own evidence over the configured window;
        a gate that passes on someone else's numbers promotes a regression.

    What it tests:
        - The offline run is called with the candidate, the online read with the
          candidate and the configured window; the decision passes with both rates.
    """
    offline = AsyncMock(return_value=_report(_PASSING))
    online_rate = AsyncMock(return_value=_PASSING)
    gate = _gate(offline, online_rate)

    decision = await gate.check(_CANDIDATE)

    offline.assert_awaited_once_with(_CANDIDATE)
    online_rate.assert_awaited_once_with(_CANDIDATE, timedelta(seconds=_WINDOW_S))
    assert (decision.passed, decision.offline_pass_rate, decision.online_pass_rate) == (
        True,
        _PASSING,
        _PASSING,
    )
    assert decision.threshold == _THRESHOLD


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("report", "online_rate", "reasons"),
    [
        (
            _report(_FAILING),
            _PASSING,
            ("offline parity: pass rate 0.60 below threshold 0.80",),
        ),
        (
            _report(_PASSING, regressions=("case-7",)),
            _PASSING,
            ("offline parity: 1 case(s) regressed against the baseline",),
        ),
        (
            _report(None),
            _PASSING,
            ("offline parity: no graded cases",),
        ),
        (
            _report(_PASSING),
            _FAILING,
            ("online canary: pass rate 0.60 below threshold 0.80",),
        ),
        (
            _report(_PASSING),
            None,
            ("online canary: no sampled answers in the last 900s",),
        ),
        (
            _report(_FAILING),
            _FAILING,
            (
                "offline parity: pass rate 0.60 below threshold 0.80",
                "online canary: pass rate 0.60 below threshold 0.80",
            ),
        ),
    ],
    ids=[
        "offline-low",
        "offline-regressed",
        "offline-ungraded",
        "online-low",
        "online-empty",
        "both",
    ],
)
async def test_threshold_gate_blocks_and_names_each_failed_check(
    report: EvalReport, online_rate: float | None, reasons: tuple[str, ...]
) -> None:
    """A failing parity run or canary blocks the promotion and says which failed.

    Why this test is important:
        A regressing candidate must not promote, and whoever reads the refusal must see
        which evidence failed; an empty canary window proves nothing live and must not
        pass.

    What it tests:
        - Each failing check (offline below threshold, an offline regression, a run with
          no graded case, online below threshold, no online samples) gives
          ``passed=False`` and a reason that names exactly the checks that failed,
          joined in order.

    Args:
        report: The offline eval report.
        online_rate: The canary's online pass rate, or ``None`` for no samples.
        reasons: The failed checks the refusal must name, in order.

    """
    gate = _gate(AsyncMock(return_value=report), AsyncMock(return_value=online_rate))

    decision = await gate.check(_CANDIDATE)

    assert not decision.passed
    assert decision.reason == "; ".join(reasons)
    assert decision.online_pass_rate == online_rate


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("offline", "online_rate", "code"),
    [
        (AsyncMock(side_effect=OSError("db down")), AsyncMock(), ErrorCode.UNAVAILABLE),
        (AsyncMock(side_effect=TimeoutError()), AsyncMock(), ErrorCode.TIMEOUT),
        (
            AsyncMock(return_value=_report(_PASSING)),
            AsyncMock(side_effect=RuntimeError("cube read")),
            ErrorCode.UNAVAILABLE,
        ),
        (
            AsyncMock(return_value=_report(_PASSING)),
            AsyncMock(side_effect=AppError(ErrorCode.NOT_FOUND, "no such prompt")),
            ErrorCode.NOT_FOUND,
        ),
    ],
    ids=["offline-error", "offline-timeout", "online-error", "coded-kept"],
)
async def test_threshold_gate_fails_closed_with_a_coded_error(
    offline: AsyncMock, online_rate: AsyncMock, code: ErrorCode
) -> None:
    """A gate that cannot evaluate raises a coded error instead of deciding.

    Why this test is important:
        A gate that swallowed a failed run or read and returned a decision could pass a
        candidate nobody evaluated; the caller must get an error it refuses on.

    What it tests:
        - An uncoded offline or online failure is ``UNAVAILABLE``, a timeout is
          ``TIMEOUT``, and a collaborator's own coded error keeps its code.

    Args:
        offline: The offline evaluator, set to fail.
        online_rate: The online rate reader, set to fail.
        code: The error code the gate must raise.

    """
    gate = _gate(offline, online_rate)

    with pytest.raises(AppError) as raised:
        _ = await gate.check(_CANDIDATE)

    assert raised.value.code == code


@pytest.mark.parametrize(
    ("threshold", "window_s"),
    [
        (1.5, _WINDOW_S),
        (-0.1, _WINDOW_S),
        (float("nan"), _WINDOW_S),
        (_THRESHOLD, 0.0),
        (_THRESHOLD, float("nan")),
    ],
    ids=[
        "threshold-high",
        "threshold-negative",
        "threshold-nan",
        "window-zero",
        "window-nan",
    ],
)
def test_config_refuses_a_bad_threshold_or_window(
    threshold: float, window_s: float
) -> None:
    """The config refuses a threshold outside [0, 1] and a window that is not positive.

    Why this test is important:
        A threshold above 1 blocks every promotion and one below 0 passes every one; a
        zero window reads no samples and blocks forever.

    What it tests:
        - Each bad value is ``INVALID_INPUT`` at construction.

    Args:
        threshold: The pass threshold to try.
        window_s: The canary window, in seconds, to try.

    """
    with pytest.raises(AppError) as raised:
        _ = EvalGateConfig(threshold=threshold, canary_window_s=window_s)

    assert raised.value.code == ErrorCode.INVALID_INPUT


def test_factory_refuses_unknown_kinds_and_missing_sources() -> None:
    """The factory refuses what it cannot build and builds a consumer kind.

    Why this test is important:
        A typo'd kind or a threshold gate with no evidence would fail at the first
        promotion instead of at boot.

    What it tests:
        - An unknown kind and a ``threshold`` kind missing either source are
          ``INVALID_INPUT``; a kind in ``backends`` is built by its factory.
    """
    online = MagicMock(spec=OnlinePassRateSource)
    threshold = EvalGateConfig(kind=EvalGateKind.THRESHOLD)
    refused = [
        lambda: eval_gate_from_config(EvalGateConfig(kind="registry")),
        lambda: eval_gate_from_config(threshold, online=online),
        lambda: eval_gate_from_config(threshold, offline=AsyncMock()),
    ]
    for build in refused:
        with pytest.raises(AppError) as raised:
            _ = build()
        assert raised.value.code == ErrorCode.INVALID_INPUT

    custom = MagicMock(spec=EvalGate)
    config = EvalGateConfig(kind="registry")
    assert (
        eval_gate_from_config(config, backends={"registry": lambda _: custom}) is custom
    )
