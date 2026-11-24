"""Unit tests for the prompt store tier: ``PromptTemplate``, the factory and ``static``.

No external boundary is involved (the ``static`` store serves injected text); a
consumer-supplied ``registry`` backend is a plain factory the test passes in.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock, create_autospec

import pytest

from techai_webutils.clients.prompt_store import (
    PromptStoreConfig,
    PromptStoreKind,
    new_prompt_store_from_config,
)
from techai_webutils.clients.prompt_store.static import StaticPromptStore
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.llm import LLMMessage
from techai_webutils.core.interfaces.prompt_store import PromptStore, PromptTemplate

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_REWRITE = "Rewrite the question so it stands alone.\nKeep names; cost is $5 {verbatim}."
"""Packaged text with characters a naive template engine would choke on."""
_VERSION_HEX = 12
"""Hex digits in a content-hash version."""
_TEMPLATES: Mapping[str, Sequence[LLMMessage]] = {
    "rag.rewrite": (LLMMessage(role="system", content=_REWRITE),),
    "rag.greet": (LLMMessage(role="user", content="Hello ${name}, ask about $$topic."),),
}


def _static() -> PromptStore:
    """Return the default store over ``_TEMPLATES``.

    Returns:
        The ``static`` prompt store.

    """
    return new_prompt_store_from_config(PromptStoreConfig(), templates=_TEMPLATES)


@pytest.mark.asyncio
async def test_new_prompt_store_from_config_returns_static_by_default() -> None:
    """Test that the default config serves the injected text unchanged.

    **Why this test is important:**
      - Adopting the seam must be a no-op: the packaged prompt text has to come back
        byte-identical, or every answer changes the day the store ships.

    **What it tests:**
      - the default kind builds ``StaticPromptStore``
      - ``get("rag.rewrite")`` returns name ``rag.rewrite``, a 12-hex content-hash
        version and messages whose content equals the injected text exactly
      - the same text always hashes to the same version, and other text to another
    """
    store = _static()

    template = await store.get("rag.rewrite")

    assert isinstance(store, StaticPromptStore)
    assert template.name == "rag.rewrite"
    assert [(m.role, m.content) for m in template.messages] == [("system", _REWRITE)]
    assert len(template.version) == _VERSION_HEX
    assert int(template.version, 16) >= 0
    same = PromptTemplate.of("rag.rewrite", _TEMPLATES["rag.rewrite"])
    other = PromptTemplate.of("rag.rewrite", [LLMMessage("system", _REWRITE + " ")])
    assert same.version == template.version
    assert other.version != template.version


def test_unknown_prompt_store_kind_fails_loudly() -> None:
    """Test that a misspelt kind, or ``registry`` with no backend, stops the boot.

    **Why this test is important:**
      - A kind is a config string; falling back silently would serve packaged prompts
        while an operator believes the registry's pinned ones are live.

    **What it tests:**
      - kind ``prompt-db`` raises ``AppError(INVALID_INPUT)``
      - kind ``registry`` with no injected backend raises ``AppError(INVALID_INPUT)``
      - kind ``registry`` with an injected backend returns what that factory builds
    """
    registry = cast("PromptStore", create_autospec(PromptStore, instance=True))
    factory = MagicMock(return_value=registry)
    config = PromptStoreConfig(kind=PromptStoreKind.REGISTRY)

    for kind in ("prompt-db", PromptStoreKind.REGISTRY):
        with pytest.raises(AppError) as caught:
            _ = new_prompt_store_from_config(
                PromptStoreConfig(kind=kind), templates=_TEMPLATES
            )
        assert caught.value.code is ErrorCode.INVALID_INPUT
    built = new_prompt_store_from_config(
        config, templates=_TEMPLATES, backends={"registry": factory}
    )

    assert built is registry
    factory.assert_called_once_with(config)


@pytest.mark.asyncio
async def test_static_get_lists_and_diffs_its_single_version() -> None:
    """Test that the static store exposes exactly one version per prompt.

    **Why this test is important:**
      - The registry kind and the eval gate call ``list_versions`` and ``diff``; the
        default store must answer them consistently instead of failing.

    **What it tests:**
      - ``list_versions`` is ``[version]``; ``get`` by that version returns the same
        template; ``diff`` of the version with itself is empty
      - an unknown name, an unknown version in ``get`` or ``diff``, and an unknown name
        in ``list_versions`` each raise ``AppError(NOT_FOUND)``
    """
    store = _static()
    template = await store.get("rag.rewrite")

    assert await store.list_versions("rag.rewrite") == [template.version]
    assert await store.get("rag.rewrite", template.version) == template
    assert not await store.diff("rag.rewrite", template.version, template.version)
    for call in (
        store.get("rag.missing"),
        store.get("rag.rewrite", "000000000000"),
        store.diff("rag.rewrite", template.version, "000000000000"),
        store.list_versions("rag.missing"),
    ):
        with pytest.raises(AppError) as caught:
            _ = await call
        assert caught.value.code is ErrorCode.NOT_FOUND


@pytest.mark.asyncio
async def test_static_put_is_read_only_coded_error() -> None:
    """Test that the static store refuses writes and pins with a coded error.

    **Why this test is important:**
      - The packaged text is the release's prompt; a write that silently vanished
        would let a deploy believe a new prompt was pinned.

    **What it tests:**
      - ``put`` and ``pin`` each raise ``AppError(FORBIDDEN)``
    """
    store = _static()
    template = await store.get("rag.rewrite")

    for call in (store.put(template), store.pin("rag.rewrite", template.version, "dev")):
        with pytest.raises(AppError) as caught:
            _ = await call
        assert caught.value.code is ErrorCode.FORBIDDEN


@pytest.mark.asyncio
async def test_render_substitutes_and_refuses_a_missing_variable() -> None:
    """Test that ``render`` fills ``$name`` placeholders and leaves other text alone.

    **Why this test is important:**
      - Prompts carry literal braces and dollar amounts; a renderer that treated them as
        placeholders would corrupt the packaged text, and a missing variable must fail
        loudly rather than send a half-filled prompt.

    **What it tests:**
      - ``render(name="Ada")`` gives ``Hello Ada, ask about $topic.`` (``$$`` is a
        literal dollar)
      - ``render()`` of a template with no placeholders returns the text unchanged, as
        fresh message objects
      - ``render()`` with ``name`` missing raises ``AppError(INVALID_INPUT)`` naming it
    """
    store = _static()
    greet = await store.get("rag.greet")
    rewrite = await store.get("rag.rewrite")

    rendered = greet.render(name="Ada")
    plain = rewrite.render()

    assert [m.content for m in rendered] == ["Hello Ada, ask about $topic."]
    assert [m.content for m in plain] == [_REWRITE]
    assert plain[0] is not rewrite.messages[0]
    with pytest.raises(AppError) as caught:
        _ = greet.render()
    assert caught.value.code is ErrorCode.INVALID_INPUT
    assert "name" in str(caught.value)
