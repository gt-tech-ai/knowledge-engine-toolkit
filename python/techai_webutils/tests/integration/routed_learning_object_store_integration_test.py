"""Integration tests for the ``object_store`` routing sample sink and reader on MinIO.

The unit suite runs over the in-memory backend; this proves the partitioned layout and
the round trip over a real S3-compatible store.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import pytest

from techai_webutils.clients.model_gateway.routed.learning.object_store import (
    ObjectStoreRoutingSampleSink,
    ObjectStoreRoutingSampleSource,
    SampleStoreSettings,
)
from techai_webutils.clients.storage.s3.s3_client import S3StorageClient
from techai_webutils.core.types.route_classifier import (
    QueryEmbedding,
    RoutingSample,
    SampleSource,
)

if TYPE_CHECKING:
    from techai_webutils.clients.storage.config import S3Config

_AT = datetime(2026, 12, 2, 23, 59, tzinfo=UTC)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_object_store_sink_round_trip_and_partitioning(s3_config: S3Config) -> None:
    """Test that samples written to MinIO come back from their day and source partition.

    **Why this test is important:**
      - The trainer reads exactly the partitions the Overlord wrote; a key layout the
        real store lists differently from the in-memory one would hide every sample.

    **What it tests:**
      - a teacher and a synthetic sample land under their own ``source=`` partition and
        are read back by that source and day only

    Args:
        s3_config: A fresh MinIO bucket wrapped in an S3Config.

    """
    settings = SampleStoreSettings(
        bucket=s3_config.bucket, prefix="router/", batch_size=5
    )
    embedding = QueryEmbedding(vector=(0.5, 0.5), model_id="embed-v1")
    async with S3StorageClient(s3_config) as storage:
        sink = ObjectStoreRoutingSampleSink(storage, settings, clock=lambda: _AT)
        for source, request in (
            (SampleSource.TEACHER, "t"),
            (SampleSource.SYNTHETIC, "s"),
        ):
            await sink.publish(
                RoutingSample(
                    org_id="org-1",
                    embedding=embedding,
                    task_class="lookup",
                    confidence=0.9,
                    prompt_version="v1",
                    trigger="audit",
                    source=source,
                    request_id=request,
                    contribute=True,
                )
            )
        await sink.aclose()
        reader = ObjectStoreRoutingSampleSource(storage, settings)
        teacher = await reader.read(
            since=date(2026, 12, 2),
            until=date(2026, 12, 2),
            sources=frozenset({SampleSource.TEACHER}),
        )
        other_day = await reader.read(
            since=date(2026, 12, 3),
            until=date(2026, 12, 3),
            sources=frozenset(SampleSource),
        )
        keys = [o.key for o in await storage.list_objects(s3_config.bucket, "router/")]

    assert [s.request_id for s in teacher] == ["t"]
    assert other_day == []
    assert sorted(k.split("/")[3] for k in keys) == ["source=synthetic", "source=teacher"]
