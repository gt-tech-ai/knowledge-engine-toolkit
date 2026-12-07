"""Eval-gated promotion: a config-selected ``EvalGate``.

``eval_gate_from_config`` builds the gate a promotion flow asks before it moves a
candidate: ``stub`` (the default) passes every candidate until a baseline and a canary
window exist; ``threshold`` runs the offline suite as a parity gate and requires the
online sampled pass rate over the canary window, each at the configured threshold. The
contract (``EvalGate``, ``GateDecision``, ``OnlinePassRateSource``) is
``core/interfaces/eval_gate``.
"""

from techai_webutils.services.eval_gate.builder import eval_gate_from_config
from techai_webutils.services.eval_gate.config import EvalGateConfig, EvalGateKind

__all__ = ["EvalGateConfig", "EvalGateKind", "eval_gate_from_config"]
