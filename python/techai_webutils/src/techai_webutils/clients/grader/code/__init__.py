"""The ``code`` grader: deterministic, hermetic checks of an answer (no I/O, no model).

Checks: ``exact_match``, ``regex``, ``contains``, ``json_schema`` (the ``grader-code``
extra), ``citation_precision``, ``citation_recall`` and ``rubric`` (a heuristic proxy).
"""

from techai_webutils.clients.grader.code.checks import (
    EXPECTED_DOCUMENT_IDS_KEY,
    EXPECTED_REFERENCE_KEY,
    CheckName,
    CheckSpec,
)
from techai_webutils.clients.grader.code.grader import (
    Check,
    CodeGrader,
    code_grader_from_checks,
)

__all__ = [
    "EXPECTED_DOCUMENT_IDS_KEY",
    "EXPECTED_REFERENCE_KEY",
    "Check",
    "CheckName",
    "CheckSpec",
    "CodeGrader",
    "code_grader_from_checks",
]
