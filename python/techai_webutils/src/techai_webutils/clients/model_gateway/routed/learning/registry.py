"""The ``object_store`` router artifact registry: the read side and the write side.

Layout under ``<prefix>/artifacts/``: one immutable directory per version holding
``artifact.json`` (the head) and the side files the trainer publishes with it (the
training manifest, the evaluation report), and ``aliases/<alias>``, a text object
holding the version an alias names. ``load`` resolves ``shadow`` and ``live`` through
their alias object and any other name as a version; ``publish`` refuses a version that
already exists (``CONFLICT``); ``move_alias`` moves ``shadow`` only, and only to a
published version. The alias write is the commit point: a run that crashes after
``publish`` leaves the previous shadow in place. The storage port has no conditional
put, so ``publish`` reads before it writes: run one writer at a time, and keep the
``live`` alias out of the writer's grants.

A version is named ``<UTC %Y%m%dT%H%M%SZ>-<first 12 hex of the manifest's SHA-256>``
(``artifact_version``), so versions sort by time and a retried run on the same manifest
names the same version.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, final, override

from techai_webutils.clients.storage.missing import is_missing_object
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.routing import (
    RouterArtifactRegistry,
    RouterArtifactSource,
)
from techai_webutils.core.types.route_classifier import RouterArtifact

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from techai_webutils.core.interfaces.storage import StorageClient

ALIASES = frozenset({"shadow", "live"})
"""The names ``load`` resolves through an alias object."""

WRITABLE_ALIAS = "shadow"
"""The only alias a writer moves."""

_ARTIFACT_FILE = "artifact.json"
"""The head's file in a version directory."""

_HASH_CHARS = 12
"""The manifest-hash characters a version carries."""


@dataclass(frozen=True, slots=True)
class RegistryLayout:
    """Where the registry lives."""

    bucket: str
    """The bucket."""
    prefix: str = ""
    """The key prefix the ``artifacts/`` tree lives under."""

    @property
    def root(self) -> str:
        """The ``artifacts`` key prefix."""
        base = self.prefix.strip("/")
        return f"{base}/artifacts" if base else "artifacts"

    def file(self, version: str, name: str) -> str:
        """Return the key of a file in a version directory.

        Args:
            version: The version.
            name: The file name.

        Returns:
            ``<root>/<version>/<name>``.

        """
        return f"{self.root}/{version}/{name}"

    def alias(self, name: str) -> str:
        """Return the key of an alias object.

        Args:
            name: The alias.

        Returns:
            ``<root>/aliases/<name>``.

        """
        return f"{self.root}/aliases/{name}"


def artifact_version(manifest: Mapping[str, object], at: datetime) -> str:
    """Return the version a run trained at ``at`` on ``manifest`` publishes under.

    Args:
        manifest: The training manifest (any JSON-ready mapping).
        at: When the run trained (UTC).

    Returns:
        ``<%Y%m%dT%H%M%SZ>-<12 hex>``.

    """
    digest = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, default=str).encode()
    ).hexdigest()
    return f"{at.strftime('%Y%m%dT%H%M%SZ')}-{digest[:_HASH_CHARS]}"


async def _read_object(storage: StorageClient, bucket: str, key: str) -> bytes | None:
    """Return an object's bytes, or ``None`` only when the store says it is absent.

    A failed call is never read as absent: ``exists`` reports a throttled or denied
    probe as ``False``, which would clear a shadow or overwrite a published version.

    Args:
        storage: The store.
        bucket: The bucket.
        key: The key.

    Returns:
        The bytes, or ``None`` when the object does not exist.

    Raises:
        AppError: ``UNAVAILABLE`` when the store fails.

    """
    try:
        return await storage.download(bucket, key)
    except Exception as exc:
        if is_missing_object(exc):
            return None
        msg = f"router artifact registry: reading {key!r} failed"
        raise AppError(ErrorCode.UNAVAILABLE, msg) from exc


@final
class ObjectStoreRouterArtifactSource(RouterArtifactSource):
    """Loads heads from the object-store registry by version or alias."""

    def __init__(self, storage: StorageClient, layout: RegistryLayout) -> None:
        """Bind the store and the layout.

        Args:
            storage: The store.
            layout: Where the registry lives.

        """
        self._storage = storage
        self._layout = layout

    @override
    async def load(self, version: str) -> RouterArtifact | None:
        """Return the head under ``version`` (or the version an alias names).

        A store failure raises ``AppError(UNAVAILABLE)``; a stored head that cannot be
        read raises ``AppError(INVALID_INPUT)``.

        Args:
            version: A version, or ``shadow`` / ``live``.

        Returns:
            The head, or ``None`` when nothing is stored under the name.

        """
        name = version
        if version in ALIASES:
            raw = await self._read(self._layout.alias(version))
            if raw is None:
                return None
            name = raw.decode().strip()
        body = await self._read(self._layout.file(name, _ARTIFACT_FILE))
        return None if body is None else RouterArtifact.from_json(body)

    async def _read(self, key: str) -> bytes | None:
        """Return an object's bytes, or ``None`` when it does not exist.

        A store failure surfaces as ``_read_object``'s ``AppError(UNAVAILABLE)``.

        Args:
            key: The key.

        Returns:
            The bytes, or ``None``.

        """
        return await _read_object(self._storage, self._layout.bucket, key)


@final
class ObjectStoreRouterArtifactRegistry(RouterArtifactRegistry):
    """Publishes immutable versions and moves the ``shadow`` alias."""

    def __init__(self, storage: StorageClient, layout: RegistryLayout) -> None:
        """Bind the store and the layout.

        Args:
            storage: The store.
            layout: Where the registry lives.

        """
        self._storage = storage
        self._layout = layout

    @override
    async def publish(
        self, artifact: RouterArtifact, *, files: Mapping[str, bytes]
    ) -> str:
        """Write ``artifact`` and ``files`` under ``artifact.version``.

        Args:
            artifact: The head.
            files: Side files (name → bytes).

        Returns:
            The version written.

        Raises:
            AppError: ``CONFLICT`` when the version exists; ``UNAVAILABLE`` when the
                store fails.

        """
        head = self._layout.file(artifact.version, _ARTIFACT_FILE)
        if await _read_object(self._storage, self._layout.bucket, head) is not None:
            msg = f"router artifact {artifact.version!r} is already published"
            raise AppError(ErrorCode.CONFLICT, msg)
        try:
            for name, body in sorted(files.items()):
                await self._put(self._layout.file(artifact.version, name), body)
            await self._put(head, artifact.to_json())
        except Exception as exc:
            msg = f"router artifact registry: publishing {artifact.version!r} failed"
            raise AppError(ErrorCode.UNAVAILABLE, msg) from exc
        return artifact.version

    @override
    async def move_alias(self, alias: str, version: str) -> None:
        """Point ``alias`` (``shadow`` only) at the published ``version``.

        Args:
            alias: The alias.
            version: A published version.

        Raises:
            AppError: ``INVALID_INPUT`` for another alias or an unpublished version;
                ``UNAVAILABLE`` when the store fails.

        """
        if alias != WRITABLE_ALIAS:
            msg = f"only the {WRITABLE_ALIAS!r} alias is moved by a writer, not {alias!r}"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        head = self._layout.file(version, _ARTIFACT_FILE)
        if await _read_object(self._storage, self._layout.bucket, head) is None:
            msg = f"router artifact {version!r} is not published"
            raise AppError(ErrorCode.INVALID_INPUT, msg)
        try:
            await self._put(self._layout.alias(alias), version.encode())
        except Exception as exc:
            msg = f"router artifact registry: moving {alias!r} failed"
            raise AppError(ErrorCode.UNAVAILABLE, msg) from exc

    async def _put(self, key: str, body: bytes) -> None:
        """Write one object.

        Args:
            key: The key.
            body: The bytes.

        """
        content_type = "application/json" if key.endswith(".json") else "text/plain"
        await self._storage.upload(self._layout.bucket, key, body, content_type)
