"""Eval graders: a config-selected ``Grader``.

The kinds are ``stub``, ``parse`` (parse quality), ``ranking`` and ``code``.

``ranking`` scores retrieval: recall@k, nDCG@k and reciprocal rank against relevance
judgments. ``code`` runs deterministic checks of the answer
(``techai_webutils.clients.grader.code``), with no I/O and no model.
"""

from techai_webutils.clients.grader.builder import (
    GraderConfig,
    GraderKind,
    grader_from_config,
)

__all__ = ["GraderConfig", "GraderKind", "grader_from_config"]
