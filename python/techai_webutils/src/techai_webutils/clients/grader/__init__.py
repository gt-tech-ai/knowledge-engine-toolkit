"""Eval graders: a config-selected ``Grader``.

The kinds are ``stub``, ``parse`` (parse quality), ``ranking``, ``code``, ``llm_judge``
and ``composite``.

``ranking`` scores retrieval: recall@k, nDCG@k and reciprocal rank against relevance
judgments. ``code`` runs deterministic checks of the answer
(``techai_webutils.clients.grader.code``), with no I/O and no model. ``llm_judge`` scores
with an injected judge model by a rubric prompt, in eval context only. ``composite``
combines child graders into one weighted verdict. ``AbstentionGrader`` wraps any of them
so a case expecting abstention passes only when the answer cites nothing.
"""

from techai_webutils.clients.grader.abstention import (
    EXPECTED_ABSTAIN_KEY,
    AbstentionGrader,
)
from techai_webutils.clients.grader.builder import (
    GraderConfig,
    GraderKind,
    grader_from_config,
)

__all__ = [
    "EXPECTED_ABSTAIN_KEY",
    "AbstentionGrader",
    "GraderConfig",
    "GraderKind",
    "grader_from_config",
]
