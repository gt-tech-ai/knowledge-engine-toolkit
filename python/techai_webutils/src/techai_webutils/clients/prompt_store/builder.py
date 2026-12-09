"""Config-selected ``PromptStore`` factory (the ``clients/dataset/builder.py`` pattern).

``PromptStoreConfig.kind`` selects ``static`` (the default: the consumer's packaged
templates, passed as ``templates``, read-only) or a consumer-supplied kind from the
injected ``backends`` mapping (``registry``: versions and pins a service keeps). An
unknown kind, or ``registry`` with no injected backend, raises
``AppError(INVALID_INPUT)``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from techai_webutils.clients.prompt_store.static import StaticPromptStore
from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from techai_webutils.core.interfaces.llm import LLMMessage
    from techai_webutils.core.interfaces.prompt_store import PromptStore


class PromptStoreKind(StrEnum):
    """The prompt store backends."""

    STATIC = "static"
    """The consumer's packaged templates, read-only (zero infrastructure)."""
    REGISTRY = "registry"
    """Versions and per-environment pins a service keeps (a consumer-supplied backend)."""


@dataclass(frozen=True, slots=True)
class PromptStoreConfig:
    """Prompt store configuration."""

    kind: str = PromptStoreKind.STATIC
    """A ``PromptStoreKind`` value or a key of the injected ``backends``."""


_NO_BACKENDS: Mapping[str, Callable[[PromptStoreConfig], PromptStore]] = (
    MappingProxyType({})
)
"""The default ``backends``."""


def new_prompt_store_from_config(
    config: PromptStoreConfig,
    *,
    templates: Mapping[str, Sequence[LLMMessage]],
    backends: Mapping[str, Callable[[PromptStoreConfig], PromptStore]] = _NO_BACKENDS,
) -> PromptStore:
    """Build the prompt store ``config.kind`` selects.

    Args:
        config: The prompt store configuration.
        templates: The consumer's packaged messages by prompt name (what ``static``
            serves).
        backends: Factories for consumer-supplied kinds (``registry``), keyed by kind.

    Returns:
        The prompt store.

    Raises:
        AppError: ``INVALID_INPUT`` for an unknown kind, or ``registry`` with no
            injected backend.

    """
    if config.kind == PromptStoreKind.STATIC:
        return StaticPromptStore(templates)
    factory = backends.get(config.kind)
    if factory is not None:
        return factory(config)
    if config.kind == PromptStoreKind.REGISTRY:
        msg = "registry prompt store backend not supplied"
        raise AppError(ErrorCode.INVALID_INPUT, msg)
    msg = f"unknown prompt_store kind: {config.kind!r}"
    raise AppError(ErrorCode.INVALID_INPUT, msg)
