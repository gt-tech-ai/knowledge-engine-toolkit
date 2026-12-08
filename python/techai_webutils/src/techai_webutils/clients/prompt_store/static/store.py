"""The ``static`` prompt store: one read-only version per packaged template.

Each injected template becomes one ``PromptTemplate`` at construction, versioned by its
content hash. ``get`` and ``list_versions`` serve that single version, ``diff`` of it with
itself is empty, and ``put`` and ``pin`` are refused (``FORBIDDEN``): the packaged text is
the release's prompt.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NoReturn, final, override

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.prompt_store import PromptStore, PromptTemplate

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from techai_webutils.core.interfaces.llm import LLMMessage


@final
class StaticPromptStore(PromptStore):
    """Serves the packaged templates it was built with; never changes."""

    def __init__(self, templates: Mapping[str, Sequence[LLMMessage]]) -> None:
        """Version each packaged template once.

        Args:
            templates: The packaged messages by prompt name.

        """
        self._templates = {
            name: PromptTemplate.of(name, messages)
            for name, messages in templates.items()
        }

    def _template(self, name: str, version: str | None = None) -> PromptTemplate:
        """Return the packaged ``name``, checking ``version`` when one is given.

        Args:
            name: The prompt's name.
            version: The version asked for; ``None`` accepts the packaged one.

        Returns:
            The packaged template.

        Raises:
            AppError: ``NOT_FOUND`` for an unknown name, or a version other than the
                packaged one.

        """
        template = self._templates.get(name)
        if template is None:
            msg = f"prompt {name} is not packaged"
            raise AppError(ErrorCode.NOT_FOUND, msg)
        if version is not None and version != template.version:
            msg = f"prompt {name} has no version {version}"
            raise AppError(ErrorCode.NOT_FOUND, msg)
        return template

    @override
    async def get(self, name: str, version: str | None = None) -> PromptTemplate:
        """Return the packaged ``name`` (its only version).

        Args:
            name: The prompt's name.
            version: The packaged version, or ``None``.

        Returns:
            The packaged template.

        """
        return self._template(name, version)

    @override
    async def list_versions(self, name: str) -> list[str]:
        """Return the packaged version of ``name``.

        Args:
            name: The prompt's name.

        Returns:
            One version.

        """
        return [self._template(name).version]

    @override
    async def diff(self, name: str, v1: str, v2: str) -> str:
        """Return the empty diff of the packaged version with itself.

        Args:
            name: The prompt's name.
            v1: The packaged version.
            v2: The packaged version.

        Returns:
            ``""``: a static store holds one version.

        """
        _ = self._template(name, v1)
        _ = self._template(name, v2)
        return ""

    @override
    async def put(self, template: PromptTemplate) -> NoReturn:
        """Refuse: the static store is read-only.

        Args:
            template: Ignored.

        Raises:
            AppError: ``FORBIDDEN``, always.

        """
        msg = f"static prompt store is read-only; cannot store {template.name}"
        raise AppError(ErrorCode.FORBIDDEN, msg)

    @override
    async def pin(self, name: str, version: str, env: str) -> NoReturn:
        """Refuse: the static store serves its packaged version everywhere.

        Args:
            name: Ignored.
            version: Ignored.
            env: Ignored.

        Raises:
            AppError: ``FORBIDDEN``, always.

        """
        msg = f"static prompt store is read-only; cannot pin {name} in {env}"
        raise AppError(ErrorCode.FORBIDDEN, msg)


if TYPE_CHECKING:
    _INTERFACE_CHECK: type[PromptStore] = StaticPromptStore
