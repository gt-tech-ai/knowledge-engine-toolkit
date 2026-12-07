"""Config-selected ``EvalGate`` factory (the ``clients/token_ledger/builder.py`` pattern).

``EvalGateConfig.kind`` selects a built-in gate (``stub``, the default, or ``threshold``)
or a consumer-supplied kind from the injected ``backends`` mapping. ``threshold`` needs
both evidence sources injected: the offline run (a closure over ``run_eval``) and the
online pass-rate source. An unknown kind, or ``threshold`` without either source, is a
coded ``AppError(INVALID_INPUT)``.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.services.eval_gate.config import EvalGateConfig, EvalGateKind
from techai_webutils.services.eval_gate.stub import StubEvalGate
from techai_webutils.services.eval_gate.threshold import ThresholdEvalGate

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from techai_webutils.core.interfaces.eval_gate import (
        EvalGate,
        OfflineEvalRun,
        OnlinePassRateSource,
    )


_DEFAULT_BACKENDS: Mapping[str, Callable[[EvalGateConfig], EvalGate]] = (
    MappingProxyType({})
)
"""The default ``backends``."""


def eval_gate_from_config(
    config: EvalGateConfig,
    *,
    offline: OfflineEvalRun | None = None,
    online: OnlinePassRateSource | None = None,
    backends: Mapping[str, Callable[[EvalGateConfig], EvalGate]] = _DEFAULT_BACKENDS,
) -> EvalGate:
    """Build the ``EvalGate`` selected by ``config.kind``; no I/O.

    Args:
        config: The gate configuration.
        offline: Runs the offline suite for a candidate; required for ``threshold``.
        online: Reads a candidate's online pass rate; required for ``threshold``.
        backends: Factories for consumer-supplied kinds, keyed by kind; a built-in kind
            name is never looked up here.

    Returns:
        The gate selected by ``config.kind``.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind or a ``threshold`` kind without
            an evidence source.

    """
    if config.kind == EvalGateKind.STUB:
        return StubEvalGate(config)
    if config.kind == EvalGateKind.THRESHOLD:
        if offline is None or online is None:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                "threshold eval gate requires an offline run and an online source",
            )
        return ThresholdEvalGate(config, offline=offline, online=online)
    factory = backends.get(config.kind)
    if factory is None:
        raise AppError(
            ErrorCode.INVALID_INPUT, f"unknown eval gate kind: {config.kind!r}"
        )
    return factory(config)
