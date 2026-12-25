"""Integration test for the ``object_store`` router artifact registry on MinIO."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from techai_webutils.clients.model_gateway.routed.learning.registry import (
    ObjectStoreRouterArtifactRegistry,
    ObjectStoreRouterArtifactSource,
    RegistryLayout,
)
from techai_webutils.clients.storage.s3.s3_client import S3StorageClient
from techai_webutils.core.types.route_classifier import DenseLayer, RouterArtifact

if TYPE_CHECKING:
    from techai_webutils.clients.storage.config import S3Config


@pytest.mark.integration
@pytest.mark.asyncio
async def test_registry_publish_and_shadow_alias_round_trip(s3_config: S3Config) -> None:
    """Test publish, then shadow, then a load through the alias, on a real store.

    **Why this test is important:**
      - The Overlord's poll reads the shadow alias the trainer moved; the alias object
        and the version directory must resolve the same way on S3 as in memory.

    **What it tests:**
      - after ``publish`` and ``move_alias``, loading ``shadow`` returns the head; a
        second candidate moves the alias to itself

    Args:
        s3_config: A fresh MinIO bucket wrapped in an S3Config.

    """
    layout = RegistryLayout(bucket=s3_config.bucket, prefix="router")
    heads = [
        RouterArtifact(
            version=version,
            embedding_model_id="embed-v1",
            classes=("lookup", "extract"),
            class_head=DenseLayer(weights=((w, 0.0), (0.0, w)), bias=(0.0, 0.0)),
        )
        for version, w in (("v1", 1.0), ("v2", 2.0))
    ]
    async with S3StorageClient(s3_config) as storage:
        registry = ObjectStoreRouterArtifactRegistry(storage, layout)
        source = ObjectStoreRouterArtifactSource(storage, layout)
        loaded = []
        for head in heads:
            await registry.move_alias("shadow", await registry.publish(head, files={}))
            loaded.append(await source.load("shadow"))

    assert loaded == heads
