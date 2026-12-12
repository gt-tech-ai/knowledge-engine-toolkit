"""The served-model rule: a catalog id names the model its endpoints actually run.

A routed catalog keys each model by a stable ``provider/model`` id, and the price table,
the routing decision and the usage ledger all report that id. An endpoint whose provider
config runs a different model would bill and report the wrong one, silently. This module
derives, from an endpoint's provider kind and model id, the catalog id that endpoint
serves, as a table keyed by ``LlmKind`` (data, not branches), so the catalog parsers can
refuse a mismatch at load.

``stub`` endpoints serve nothing real and are exempt. An id the table cannot read (a
Bedrock inference-profile ARN, say) is refused too: an entry nobody can verify is the
mis-declaration this rule exists to stop.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.types.llm import LlmKind

if TYPE_CHECKING:
    from collections.abc import Callable

_BEDROCK_REGION_PREFIX = re.compile(r"^(?:us|eu|apac|global)\.")
"""A cross-region inference profile's leading region, stripped to the model's own id."""
_BEDROCK_ID = re.compile(r"^(?P<vendor>[a-z0-9-]+)\.(?P<model>[a-z0-9][a-z0-9.:-]*)$")
"""A Bedrock model id once its region prefix is gone: ``<vendor>.<model>``."""
_BEDROCK_SUFFIX = re.compile(r"(?:-\d{8})?(?:-v\d+(?::\d+)?)?$")
"""A Bedrock model id's release date (``-YYYYMMDD``) and version (``-v1:0``)."""


def _bedrock(model: str) -> str | None:
    """Return the catalog id of a Bedrock model or inference-profile id.

    Args:
        model: The Bedrock model id.

    Returns:
        ``<vendor>/<model>`` without the region, date and version, or ``None`` for an id
        that has not that shape (an ARN).

    """
    match = _BEDROCK_ID.match(_BEDROCK_REGION_PREFIX.sub("", model, count=1))
    if match is None:
        return None
    name = _BEDROCK_SUFFIX.sub("", match["model"])
    return f"{match['vendor']}/{name}" if name else None


def _prefixed(family: str) -> Callable[[str], str | None]:
    """Return the table row for a provider whose models are ``<family>/<model>``.

    Args:
        family: The catalog id's provider prefix.

    Returns:
        The row.

    """
    return lambda model: f"{family}/{model}"


def _own_id(model: str) -> str | None:
    """Return ``model`` when it is already ``vendor/model`` (OpenRouter), else ``None``.

    Args:
        model: The provider's model id.

    Returns:
        ``model`` when it is already ``vendor/model``, else ``None``.

    """
    return model if "/" in model else None


def _no_family(_model: str) -> str | None:
    """Return ``None``: the kind names no provider family (see ``check_served``).

    Args:
        _model: The provider's model id.

    Returns:
        ``None``.

    """
    return None


_TABLE: dict[LlmKind, Callable[[str], str | None]] = {
    LlmKind.BEDROCK: _bedrock,
    LlmKind.OLLAMA: _prefixed("ollama"),
    LlmKind.ANTHROPIC: _prefixed("anthropic"),
    LlmKind.OPENAI: _prefixed("openai"),
    LlmKind.GOOGLE: _prefixed("google"),
    LlmKind.OPENROUTER: _own_id,
    LlmKind.OPENAI_COMPATIBLE: _no_family,
}
"""Provider kind → how its model id maps to the catalog id it serves."""


def served_catalog_id(kind: LlmKind, model: str) -> str | None:
    """Return the catalog id an endpoint of ``kind`` running ``model`` serves.

    Args:
        kind: The endpoint's provider kind.
        model: The provider's model id.

    Returns:
        The catalog id, or ``None`` when the kind is exempt (``stub``), names no provider
        family (``openai_compatible``) or the id cannot be read.

    """
    row = _TABLE.get(kind)
    if row is None or not model:
        return None
    return row(model)


def check_served(catalog_id: str, endpoint: str, kind: LlmKind, model: str) -> None:
    """Refuse a catalog entry whose endpoint runs a different model.

    ``openai_compatible`` names no provider family, so the catalog id's model part (after
    its last ``/``) must equal the endpoint's model.

    Args:
        catalog_id: The catalog id the entry sits under.
        endpoint: The endpoint's name, for the error.
        kind: The endpoint's provider kind.
        model: The provider's model id the endpoint runs.

    Raises:
        AppError: ``INVALID_INPUT`` naming the catalog id, the endpoint and the served
            model, when the endpoint does not serve the catalog id or cannot be read.

    """
    if kind is LlmKind.STUB:
        return
    where = f"catalog model {catalog_id} endpoint {endpoint}"
    if kind is LlmKind.OPENAI_COMPATIBLE:
        if model != catalog_id.rsplit("/", 1)[-1]:
            msg = f"{where} serves model {model!r}, not the catalog id's model"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        return
    served = served_catalog_id(kind, model)
    if served is None:
        msg = f"cannot tell which model {where} serves; name a model id (got {model!r})"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    if served != catalog_id:
        msg = f"{where} serves {model!r} ({served}), not {catalog_id}"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
