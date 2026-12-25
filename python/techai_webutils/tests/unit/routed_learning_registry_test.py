"""Unit tests for the ``object_store`` router artifact registry (read and write sides).

Round trips run over the in-memory storage backend (shipped production code); failure
paths over an autospec ``StorageClient`` mock.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from techai_webutils.clients.model_gateway.routed.learning import (
    RouterArtifactSourceKind,
    router_artifact_registry_from_config,
    router_artifact_source_from_config,
)
from techai_webutils.clients.model_gateway.routed.learning.registry import (
    ObjectStoreRouterArtifactRegistry,
    ObjectStoreRouterArtifactSource,
    RegistryLayout,
    artifact_version,
)
from techai_webutils.clients.storage.memory.client import InMemoryStorageClient
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.storage import StorageClient
from techai_webutils.core.types.route_classifier import DenseLayer, RouterArtifact

_LAYOUT = RegistryLayout(bucket="training", prefix="router")
_HASH_CHARS = 12
"""The manifest-hash characters a version carries."""


def _artifact(version: str) -> RouterArtifact:
    """Return a small artifact with a hidden layer and every head.

    Args:
        version: Its registry version.

    Returns:
        The artifact.

    """
    hidden = DenseLayer(weights=((0.5, -0.25), (1.0, 0.0)), bias=(0.0, 0.125))
    return RouterArtifact(
        version=version,
        embedding_model_id="embed-v1",
        classes=("lookup", "extract"),
        hidden=hidden,
        class_head=DenseLayer(weights=((1.0, 2.0), (-1.0, 0.5)), bias=(0.0, 0.0)),
        complexity_head=DenseLayer(
            weights=((0.1, 0.2), (0.3, 0.4), (0.5, 0.6)), bias=(0.0, 0.0, 0.0)
        ),
        needs_head=DenseLayer(
            weights=tuple((0.0, 0.0) for _ in range(5)), bias=(0.0,) * 5
        ),
    )


def test_artifact_round_trips_through_json() -> None:
    """Test that every layer of a head survives ``to_json`` / ``from_json``.

    **Why this test is important:**
      - The Overlord plans with exactly the head the trainer fitted; a lost layer or a
        reordered class list silently changes every routing decision.

    **What it tests:**
      - an artifact with all four layers round-trips equal; a truncated document
        raises ``INVALID_INPUT``
    """
    artifact = _artifact("v1")

    assert RouterArtifact.from_json(artifact.to_json()) == artifact
    with pytest.raises(AppError) as raised:
        _ = RouterArtifact.from_json(b'{"version": "v1"}')
    assert raised.value.code == ErrorCode.INVALID_INPUT


def test_artifact_version_is_time_then_manifest_hash() -> None:
    """Test that a version names when it was trained and what it was trained on.

    **Why this test is important:**
      - Versions sort by time for an operator and the same manifest always hashes the
        same, so a retried run is recognised instead of published twice.

    **What it tests:**
      - the version is ``<UTC timestamp>-<12 hex>``, stable for the same manifest and
        different for another
    """
    at = datetime(2026, 12, 1, 9, 30, 5, tzinfo=UTC)

    one = artifact_version({"rows": 10, "seed": 7}, at)
    again = artifact_version({"seed": 7, "rows": 10}, at)
    other = artifact_version({"rows": 11, "seed": 7}, at)

    assert one.startswith("20261201T093005Z-")
    assert len(one.split("-")[1]) == _HASH_CHARS
    assert (one == again, one == other) == (True, False)


@pytest.mark.asyncio
async def test_publish_then_move_shadow_is_what_the_source_loads() -> None:
    """Test the write side end to end: publish a version, point shadow at it, load it.

    **Why this test is important:**
      - Promotion is "publish, then move the alias"; the Overlord's next poll must load
        the new candidate through the shadow alias and the exact version.

    **What it tests:**
      - the version's files land in its directory, the alias resolves, an absent
        version and an unset alias load ``None``
    """
    storage = InMemoryStorageClient()
    registry = ObjectStoreRouterArtifactRegistry(storage, _LAYOUT)
    source = ObjectStoreRouterArtifactSource(storage, _LAYOUT)
    before = await source.load("shadow")

    version = await registry.publish(_artifact("v1"), files={"manifest.json": b"{}"})
    await registry.move_alias("shadow", version)

    keys = sorted(o.key for o in await storage.list_objects("training", "router/"))
    assert before is None
    assert keys == [
        "router/artifacts/aliases/shadow",
        "router/artifacts/v1/artifact.json",
        "router/artifacts/v1/manifest.json",
    ]
    assert await source.load("shadow") == _artifact("v1")
    assert await source.load("v1") == _artifact("v1")
    assert await source.load("v2") is None


@pytest.mark.asyncio
async def test_registry_refuses_a_live_alias_a_republish_and_an_unknown_version() -> None:
    """Test the registry's guards: shadow only, versions immutable, aliases to real ones.

    **Why this test is important:**
      - Going live is a reviewed config change, never an alias the trainer can move;
        an overwritten version would change a head the Overlord already trusts.

    **What it tests:**
      - ``move_alias("live", …)`` raises ``INVALID_INPUT``; publishing an existing
        version raises ``CONFLICT``; moving shadow to an unpublished version raises
        ``INVALID_INPUT``
    """
    storage = InMemoryStorageClient()
    registry = ObjectStoreRouterArtifactRegistry(storage, _LAYOUT)
    _ = await registry.publish(_artifact("v1"), files={})

    cases = (
        (registry.move_alias("live", "v1"), ErrorCode.INVALID_INPUT),
        (registry.publish(_artifact("v1"), files={}), ErrorCode.CONFLICT),
        (registry.move_alias("shadow", "v9"), ErrorCode.INVALID_INPUT),
    )
    for call, code in cases:
        with pytest.raises(AppError) as raised:
            await call
        assert raised.value.code == code


@pytest.mark.asyncio
async def test_source_raises_unavailable_when_the_store_fails() -> None:
    """Test that an unreadable registry is a coded failure, not an empty one.

    **Why this test is important:**
      - The distilled classifier keeps its last good head on ``UNAVAILABLE`` but clears
        the shadow on ``None``; reporting an outage as "nothing there" would drop it.

    **What it tests:**
      - a download raising ``OSError`` or a throttled SDK error surfaces as
        ``AppError(UNAVAILABLE)``; only an SDK ``NoSuchKey`` reads as ``None``
      - ``publish`` over a throttled store raises ``UNAVAILABLE`` and writes nothing,
        rather than reading the outage as "not published" and overwriting a version
    """
    mock = cast("MagicMock", create_autospec(StorageClient, instance=True))
    mock.download = AsyncMock(
        side_effect=[OSError("reset"), _SdkError("SlowDown"), _SdkError("NoSuchKey")]
    )
    source = ObjectStoreRouterArtifactSource(cast("StorageClient", mock), _LAYOUT)
    for _ in range(2):
        with pytest.raises(AppError) as raised:
            _ = await source.load("v1")
        assert raised.value.code == ErrorCode.UNAVAILABLE
    assert await source.load("v1") is None

    mock.download = AsyncMock(side_effect=_SdkError("SlowDown"))
    registry = ObjectStoreRouterArtifactRegistry(cast("StorageClient", mock), _LAYOUT)
    with pytest.raises(AppError) as refused:
        _ = await registry.publish(_artifact("v1"), files={})

    assert refused.value.code == ErrorCode.UNAVAILABLE
    cast("AsyncMock", mock.upload).assert_not_awaited()


class _SdkError(Exception):
    """An SDK error shaped like botocore's ``ClientError`` (a ``response`` code)."""

    def __init__(self, code: str) -> None:
        """Carry ``code`` as the response's error code.

        Args:
            code: The S3 error code.

        """
        super().__init__(code)
        self.response: dict[str, dict[str, str]] = {"Error": {"Code": code}}


def test_factories_build_object_store_and_refuse_bad_config() -> None:
    """Test the source and registry factories for the ``object_store`` kind.

    **Why this test is important:**
      - The kind is selected from config; a missing bucket or store must fail at boot.

    **What it tests:**
      - ``object_store`` with storage and a bucket builds both sides; ``none`` builds no
        registry writer; a missing bucket or storage, or an unknown kind, raises
        ``INVALID_INPUT``
    """
    storage = InMemoryStorageClient()
    raw = {"kind": RouterArtifactSourceKind.OBJECT_STORE, "bucket": "training"}

    source = router_artifact_source_from_config(raw, storage=storage)
    registry = router_artifact_registry_from_config(raw, storage=storage)

    assert isinstance(source, ObjectStoreRouterArtifactSource)
    assert isinstance(registry, ObjectStoreRouterArtifactRegistry)
    for bad, store in (
        (raw, None),
        ({"kind": "object_store"}, storage),
        ({"kind": "none"}, storage),
        ({"kind": "git"}, storage),
    ):
        with pytest.raises(AppError) as raised:
            _ = router_artifact_registry_from_config(bad, storage=store)
        assert raised.value.code == ErrorCode.INVALID_INPUT
