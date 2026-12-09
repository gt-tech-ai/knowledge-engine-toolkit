"""The prompt store tier: versioned prompt templates behind one seam.

``new_prompt_store_from_config`` builds the ``PromptStore`` a ``PromptStoreConfig``
names: ``static`` (the default; the consumer's packaged text, read-only, so adopting the
seam changes no prompt) or a consumer-supplied kind from ``backends`` (``registry``:
versions and per-environment pins kept by a service). KE holds no prompt text.
"""

from techai_webutils.clients.prompt_store.builder import (
    PromptStoreConfig,
    PromptStoreKind,
    new_prompt_store_from_config,
)
from techai_webutils.core.interfaces.prompt_store import PromptStore, PromptTemplate

__all__ = [
    "PromptStore",
    "PromptStoreConfig",
    "PromptStoreKind",
    "PromptTemplate",
    "new_prompt_store_from_config",
]
