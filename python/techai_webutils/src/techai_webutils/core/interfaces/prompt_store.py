"""``PromptStore`` — versioned prompt templates, read by name, pinned per environment.

A ``PromptTemplate`` is a named list of ``LLMMessage``s (the LLM tier's own message type)
whose ``version`` is the content hash of those messages, so the same text always has the
same version. ``render`` fills ``$name`` / ``${name}`` placeholders; ``$$`` is a literal
dollar and any other ``$`` is left as written, so packaged text with braces or dollar
amounts renders unchanged.

A store serves the latest (or the pinned) version of a name, lists and diffs versions,
stores a new one and pins one to an environment. The ``static`` default is read-only.
"""

from __future__ import annotations

import hashlib
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.llm import LLMMessage

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_VERSION_HEX = 12
"""Hex digits of the content hash a version keeps."""
_PLACEHOLDER = re.compile(
    r"\$(?:(?P<dollar>\$)|\{(?P<braced>\w+)\}|(?P<named>[A-Za-z_]\w*))"
)
"""A ``$$``, ``${name}`` or ``$name`` placeholder."""


def content_version(messages: Sequence[LLMMessage]) -> str:
    """Return the content-hash version of ``messages`` (12 hex digits of SHA-256).

    Args:
        messages: The template's messages, in order.

    Returns:
        The version: equal for equal roles and text, different otherwise.

    """
    body = json.dumps([[m.role, m.content] for m in messages], ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:_VERSION_HEX]


def _fill(text: str, variables: Mapping[str, str], name: str) -> str:
    """Replace the placeholders in ``text`` with ``variables``.

    Args:
        text: One message's text.
        variables: The values by placeholder name.
        name: The template's name, for the error.

    Returns:
        The filled text; a placeholder with no value raises ``AppError(INVALID_INPUT)``
        naming it.

    """

    def replace(match: re.Match[str]) -> str:
        """Return the value of one placeholder.

        Args:
            match: The placeholder.

        Returns:
            ``$`` for ``$$``, else the variable's value.

        Raises:
            AppError: ``INVALID_INPUT`` when the variable has no value.

        """
        if match.group("dollar"):
            return "$"
        key = match.group("braced") or match.group("named")
        if key not in variables:
            msg = f"prompt {name} needs variable {key!r}"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        return variables[key]

    return _PLACEHOLDER.sub(replace, text)


@dataclass(frozen=True, slots=True)
class PromptTemplate:
    """One version of a named prompt."""

    name: str
    """The prompt's name, e.g. ``rag.generation`` or ``eval.judge.faithfulness``."""
    version: str
    """The content hash of ``messages`` (``content_version``)."""
    messages: tuple[LLMMessage, ...]
    """The messages, in order; ``render`` returns fresh copies to send."""
    metadata: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    """Free-form labels (author, change note); never part of the version."""

    @classmethod
    def of(
        cls,
        name: str,
        messages: Sequence[LLMMessage],
        metadata: Mapping[str, str] | None = None,
    ) -> PromptTemplate:
        """Return the template of ``messages``, versioned by their content hash.

        Args:
            name: The prompt's name.
            messages: The messages, in order.
            metadata: Free-form labels; ``None`` for none.

        Returns:
            The template.

        """
        copies = tuple(LLMMessage(role=m.role, content=m.content) for m in messages)
        return cls(
            name=name,
            version=content_version(copies),
            messages=copies,
            metadata=MappingProxyType(dict(metadata or {})),
        )

    def render(self, **variables: str) -> list[LLMMessage]:
        """Return fresh messages with the placeholders filled from ``variables``.

        Args:
            **variables: The values by placeholder name.

        Returns:
            New ``LLMMessage``s; text without placeholders is returned unchanged.

        """
        return [
            LLMMessage(role=m.role, content=_fill(m.content, variables, self.name))
            for m in self.messages
        ]


class PromptStore(ABC):
    """Serves versioned prompt templates by name."""

    @abstractmethod
    async def get(self, name: str, version: str | None = None) -> PromptTemplate:
        """Return ``name`` at ``version``, or the version in force when ``None``.

        Args:
            name: The prompt's name.
            version: A content-hash version; ``None`` for the pinned or latest one.

        Returns:
            The template.

        Raises:
            AppError: ``NOT_FOUND`` for an unknown name or version.

        """

    @abstractmethod
    async def list_versions(self, name: str) -> list[str]:
        """Return the versions of ``name``, oldest first.

        Args:
            name: The prompt's name.

        Returns:
            The versions.

        Raises:
            AppError: ``NOT_FOUND`` for an unknown name.

        """

    @abstractmethod
    async def diff(self, name: str, v1: str, v2: str) -> str:
        """Return a unified text diff from ``v1`` to ``v2`` of ``name``.

        Args:
            name: The prompt's name.
            v1: The older version.
            v2: The newer version.

        Returns:
            The diff; empty when the two are the same.

        Raises:
            AppError: ``NOT_FOUND`` for an unknown name or version.

        """

    @abstractmethod
    async def put(self, template: PromptTemplate) -> str:
        """Store ``template`` as a version of its name.

        Args:
            template: The template to store.

        Returns:
            Its version.

        Raises:
            AppError: ``FORBIDDEN`` from a read-only store.

        """

    @abstractmethod
    async def pin(self, name: str, version: str, env: str) -> None:
        """Make ``version`` the one ``get(name)`` serves in ``env``.

        Args:
            name: The prompt's name.
            version: The version to serve.
            env: The environment (a config profile).

        Raises:
            AppError: ``FORBIDDEN`` from a read-only store; ``NOT_FOUND`` for an unknown
                name or version.

        """
