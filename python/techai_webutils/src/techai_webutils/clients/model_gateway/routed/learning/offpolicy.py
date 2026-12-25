"""The self-normalised inverse-propensity (SNIPS) estimate of a routing policy's value.

Logged decisions say which model the ranker served, with the probability it had of
choosing it (``propensity``) and the reward the answer earned. For a deterministic
target policy (task class → model), SNIPS weighs each logged row whose model the target
would also choose by ``1 / propensity`` and normalises by the summed weights; the
effective sample size ``(Σw)² / Σw²`` says how much evidence the estimate rests on. Rows
served after a failover (``served_rank > 0``) were not the ranker's choice and rows with
no positive propensity cannot be reweighted; both are excluded.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


@dataclass(frozen=True, slots=True)
class LoggedDecision:
    """One routed call as the decision log recorded it."""

    task_class: str
    """The class the call was routed under."""
    model_id: str
    """The model that served it."""
    propensity: float
    """The probability the ranker had of choosing that model."""
    reward: float
    """The answer's reward (a judge score or task success)."""
    served_rank: int = 0
    """The served model's rank in the plan (0: the ranker's own choice)."""


@dataclass(frozen=True, slots=True)
class OffPolicyEstimate:
    """A target policy's estimated value on one class."""

    value: float
    """The SNIPS estimate (0 when no row matches the target)."""
    ess: float
    """The effective sample size of the matching rows."""
    rows: int
    """The usable logged rows of the class."""


def snips_by_class(
    logged: Sequence[LoggedDecision], target: Callable[[str], str]
) -> dict[str, OffPolicyEstimate]:
    """Return the SNIPS estimate of ``target`` for every class in ``logged``.

    Args:
        logged: The decision log.
        target: The policy evaluated: task class → the model it would serve.

    Returns:
        Class → estimate, for every class with a usable row.

    """
    by_class: defaultdict[str, list[LoggedDecision]] = defaultdict(list)
    for row in logged:
        if row.served_rank == 0 and row.propensity > 0:
            by_class[row.task_class].append(row)
    estimates: dict[str, OffPolicyEstimate] = {}
    for task_class, rows in sorted(by_class.items()):
        chosen = target(task_class)
        weights = [1.0 / r.propensity for r in rows if r.model_id == chosen]
        rewards = [r.reward for r in rows if r.model_id == chosen]
        total = sum(weights)
        value = (
            sum(w * r for w, r in zip(weights, rewards, strict=True)) / total
            if total
            else 0.0
        )
        ess = total**2 / sum(w * w for w in weights) if weights else 0.0
        estimates[task_class] = OffPolicyEstimate(value=value, ess=ess, rows=len(rows))
    return estimates
