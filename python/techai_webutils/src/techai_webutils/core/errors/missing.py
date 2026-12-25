"""Tell a missing object from a failed storage call, whatever the backend raised.

The memory backend raises ``NotFoundError`` for an absent key; the S3 backend lets the
SDK's ``NoSuchKey`` / 404 error through. A caller that must not treat an outage as an
absent object (a registry that would clear its shadow, or overwrite a published
version) asks ``is_missing_object`` instead of trusting ``exists``, which reports a
failed probe as absent.
"""

from __future__ import annotations

from typing import cast

from techai_webutils.core.errors import AppError, ErrorCode

_MISSING_CODES = frozenset({"404", "NoSuchKey", "NotFound"})
"""The S3 error codes that mean the key does not exist."""


def is_missing_object(exc: BaseException) -> bool:
    """Report whether a storage failure means the object does not exist.

    Args:
        exc: What a storage call raised.

    Returns:
        True for a coded ``NOT_FOUND``, or an SDK error whose response code is 404 /
        ``NoSuchKey``; False for any other failure.

    """
    if isinstance(exc, AppError):
        return exc.code == ErrorCode.NOT_FOUND
    response = cast("dict[str, dict[str, str]]", getattr(exc, "response", {}))
    return response.get("Error", {}).get("Code") in _MISSING_CODES
