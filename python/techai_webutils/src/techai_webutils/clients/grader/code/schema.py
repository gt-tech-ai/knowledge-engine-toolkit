"""The ``json_schema`` check's backend: ``jsonschema`` (the ``grader-code`` extra).

``checks.py`` imports this module only when a ``json_schema`` check is built, so the
default import graph never pulls ``jsonschema``. The schema must be a JSON object; it is
validated against its own dialect (``$schema``, else the latest) when the check is built.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for

from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from techai_webutils.clients.grader.code.checks import Score, ScoreFn
    from techai_webutils.core.interfaces.dataset import EvalCase
    from techai_webutils.core.interfaces.grader import EvalOutput

    type Json = str | int | float | bool | Mapping[str, Json] | Sequence[Json] | None
    """A decoded JSON document, as the validator accepts it."""


def _schema(text: str) -> dict[str, object]:
    """Parse the check's schema, which must be a JSON object.

    Args:
        text: The schema's JSON text.

    Returns:
        The schema.

    Raises:
        AppError: ``INVALID_INPUT`` when ``text`` is not a JSON object.

    """
    try:
        schema = cast("object", json.loads(text))
    except ValueError as exc:
        msg = "json_schema check schema is not JSON"
        raise AppError(ErrorCode.INVALID_INPUT, msg) from exc
    if not isinstance(schema, dict):
        msg = "json_schema check schema must be a JSON object"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    return cast("dict[str, object]", schema)


def json_schema_check(text: str) -> ScoreFn:
    """Build the ``json_schema`` scoring function for the schema ``text``.

    Args:
        text: The schema's JSON text.

    Returns:
        A function scoring 1 when the answer is JSON valid against the schema, else 0.

    Raises:
        AppError: ``INVALID_INPUT`` for a schema that is not a JSON object or not a valid
            schema.

    """
    schema = _schema(text)
    validator_cls = validator_for(schema)
    try:
        validator_cls.check_schema(schema)
    except SchemaError as exc:
        msg = f"json_schema check schema is invalid: {exc.message}"
        raise AppError(ErrorCode.INVALID_INPUT, msg) from exc
    validator = validator_cls(schema)

    def score(_case: EvalCase, output: EvalOutput) -> Score:
        """Score 1 when the answer is JSON valid against the schema.

        Args:
            _case: The eval case (unused).
            output: The output.

        Returns:
            The score and rationale.

        """
        try:
            document = cast("Json", json.loads(output.answer))
        except ValueError:
            return 0.0, "answer is not JSON"
        error = next(iter(validator.iter_errors(document)), None)
        return (1.0, "valid") if error is None else (0.0, error.message)

    return score
