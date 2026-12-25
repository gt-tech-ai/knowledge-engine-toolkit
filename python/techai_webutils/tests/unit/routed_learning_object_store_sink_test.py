"""Unit tests for the ``object_store`` routing sample sink and reader.

Round trips run over the in-memory storage backend (shipped production code, the storage
family's default kind); failure paths run over an autospec mock of ``StorageClient``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from techai_webutils.clients.model_gateway.routed.learning import (
    RoutingSampleSinkKind,
    routing_sample_sink_from_config,
    routing_sample_source_from_config,
)
from techai_webutils.clients.model_gateway.routed.learning.object_store import (
    ObjectStoreRoutingSampleSink,
    ObjectStoreRoutingSampleSource,
    SampleStoreSettings,
)
from techai_webutils.clients.storage.memory.client import InMemoryStorageClient
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.metrics import MetricCounter
from techai_webutils.core.interfaces.storage import StorageClient
from techai_webutils.core.types.route_classifier import (
    QueryEmbedding,
    RoutingSample,
    SampleSource,
)

if TYPE_CHECKING:
    from collections.abc import Callable

_BUCKET = "training"
_PREFIX = "router"
_AT = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
_DAY = date(2026, 12, 1)
_EMBEDDING = QueryEmbedding(vector=(0.1, 0.2), model_id="embed-v1")
_LAYOUT = SampleStoreSettings(bucket=_BUCKET, prefix=_PREFIX)
_FAILED_UPLOADS = 3
"""The uploads the failure test makes fail."""


class _SdkError(Exception):
    """An SDK error shaped like botocore's ``ClientError`` (a ``response`` code)."""

    def __init__(self, code: str) -> None:
        """Carry ``code`` as the response's error code.

        Args:
            code: The S3 error code.

        """
        super().__init__(code)
        self.response: dict[str, dict[str, str]] = {"Error": {"Code": code}}


"""The uploads the failure test makes fail."""


def _sample(
    source: SampleSource = SampleSource.TEACHER,
    *,
    contribute: bool = True,
    request_id: str = "req-1",
) -> RoutingSample:
    """Return a sample of ``source``.

    Args:
        source: Where the label came from.
        contribute: The tenant's opt-in.
        request_id: The request labelled.

    Returns:
        The sample.

    """
    return RoutingSample(
        org_id="org-1",
        embedding=_EMBEDDING,
        task_class="lookup",
        confidence=0.7,
        prompt_version="teacher-v1",
        trigger="audit",
        source=source,
        request_id=request_id,
        contribute=contribute,
    )


def _mock_storage() -> tuple[StorageClient, MagicMock]:
    """Return an autospec storage mock, typed both as the client and as the mock.

    Returns:
        The client view and the mock view of the same object.

    """
    mock = cast("MagicMock", create_autospec(StorageClient, instance=True))
    return cast("StorageClient", mock), mock


def _counter() -> tuple[MagicMock, Callable[[str], int]]:
    """Return a counter mock and a function counting its calls by ``result``.

    Returns:
        The counter and the per-result call count.

    """
    increment = MagicMock()
    counter = MagicMock(spec=MetricCounter)
    counter.inc = increment

    def count(result: str) -> int:
        return sum(1 for c in increment.call_args_list if c.kwargs == {"result": result})

    return counter, count


def _sink(
    storage: StorageClient, counter: MetricCounter | None = None, **kwargs: int
) -> ObjectStoreRoutingSampleSink:
    """Return a sink over ``storage`` with a fixed clock.

    Args:
        storage: Where batches go.
        counter: The result counter.
        **kwargs: ``batch_size`` / ``max_buffer`` overrides.

    Returns:
        The sink.

    """
    return ObjectStoreRoutingSampleSink(
        storage,
        SampleStoreSettings(bucket=_BUCKET, prefix=_PREFIX, **kwargs),
        counter=counter,
        clock=lambda: _AT,
    )


@pytest.mark.asyncio
async def test_samples_round_trip_partitioned_by_date_and_source() -> None:
    """Test that published samples are read back from their date and source partition.

    **Why this test is important:**
      - The trainer builds its set by window and source; a sample written under the
        wrong partition is never trained on.

    **What it tests:**
      - teacher and replay samples land under ``date=…/source=…/``
      - the reader returns each, stamped with the publish time, filtered by source
    """
    storage = InMemoryStorageClient()
    sink = _sink(storage, batch_size=10)
    await sink.publish(_sample(request_id="t1"))
    await sink.publish(_sample(SampleSource.REPLAY, contribute=False, request_id="r1"))
    await sink.aclose()

    keys = sorted(o.key for o in await storage.list_objects(_BUCKET, _PREFIX))
    reader = ObjectStoreRoutingSampleSource(storage, _LAYOUT)
    replay = await reader.read(
        since=_DAY, until=_DAY, sources=frozenset({SampleSource.REPLAY})
    )
    both = await reader.read(since=_DAY, until=_DAY, sources=frozenset(SampleSource))

    assert [k.rsplit("/", 1)[0] for k in keys] == [
        "router/samples/date=2026-12-01/source=replay",
        "router/samples/date=2026-12-01/source=teacher",
    ]
    assert [s.request_id for s in replay] == ["r1"]
    assert sorted(s.request_id for s in both) == ["r1", "t1"]
    assert {s.created_at for s in both} == {_AT}


@pytest.mark.asyncio
async def test_teacher_sample_without_opt_in_is_never_written() -> None:
    """Test that a tenant that did not opt in contributes nothing to the store.

    **Why this test is important:**
      - Training on a tenant's traffic without its opt-in breaks the platform's privacy
        promise; the sink is where the opt-in is enforced.

    **What it tests:**
      - an opted-out teacher sample is counted ``opted_out`` and never uploaded
    """
    storage, mock = _mock_storage()
    counter, count = _counter()
    sink = _sink(storage, counter, batch_size=1)

    await sink.publish(_sample(contribute=False))
    await sink.aclose()

    cast("AsyncMock", mock.upload).assert_not_awaited()
    assert count("opted_out") == 1


@pytest.mark.asyncio
async def test_storage_failure_is_counted_not_raised() -> None:
    """Test that a failing store loses the batch quietly instead of failing the caller.

    **Why this test is important:**
      - The teacher publishes from the Overlord's background queue; a raised storage
        error there would kill the worker for every later label.

    **What it tests:**
      - an upload raising ``UNAVAILABLE``, ``OSError`` or an SDK error that is neither
        (an S3 ``AccessDenied`` passes through the S3 backend unwrapped) is counted
        ``error`` and ``publish`` returns normally
    """
    storage, mock = _mock_storage()
    mock.upload = AsyncMock(
        side_effect=[
            AppError(ErrorCode.UNAVAILABLE, "down"),
            OSError("reset"),
            _SdkError("AccessDenied"),
        ]
    )
    counter, count = _counter()
    sink = _sink(storage, counter, batch_size=1)

    await sink.publish(_sample(request_id="a"))
    await sink.publish(_sample(request_id="b"))
    await sink.publish(_sample(request_id="c"))

    assert count("error") == _FAILED_UPLOADS


@pytest.mark.asyncio
async def test_full_buffer_drops_the_oldest_sample() -> None:
    """Test that a buffer at capacity drops its oldest sample and counts it.

    **Why this test is important:**
      - A store that is slow under load must not grow the Overlord's memory without
        bound; the newest labels are the most useful to keep.

    **What it tests:**
      - with ``max_buffer=2`` and no flush, a third sample drops the first
    """
    storage = InMemoryStorageClient()
    counter, count = _counter()
    sink = _sink(storage, counter, batch_size=10, max_buffer=2)

    for request in ("a", "b", "c"):
        await sink.publish(_sample(request_id=request))
    await sink.aclose()
    reader = ObjectStoreRoutingSampleSource(storage, _LAYOUT)
    kept = await reader.read(since=_DAY, until=_DAY, sources=frozenset(SampleSource))

    assert sorted(s.request_id for s in kept) == ["b", "c"]
    assert count("dropped") == 1


@pytest.mark.asyncio
async def test_reader_skips_and_counts_unreadable_lines() -> None:
    """Test that one corrupt line does not lose the batch around it.

    **Why this test is important:**
      - A partial write or a hand-edited file must not stop a training run.

    **What it tests:**
      - a file with a garbage line yields its good line and counts ``unreadable``
    """
    storage = InMemoryStorageClient()
    good = _sample(request_id="ok").to_json()
    await storage.upload(
        _BUCKET,
        "router/samples/date=2026-12-01/source=teacher/x.jsonl",
        good + b"\nnot json\n",
        "application/x-ndjson",
    )
    counter, count = _counter()
    reader = ObjectStoreRoutingSampleSource(storage, _LAYOUT, counter=counter)

    read = await reader.read(since=_DAY, until=_DAY, sources=frozenset(SampleSource))

    assert [s.request_id for s in read] == ["ok"]
    assert count("unreadable") == 1


@pytest.mark.asyncio
async def test_reader_raises_unavailable_when_the_store_fails() -> None:
    """Test that the reader fails loudly when the store cannot be listed.

    **Why this test is important:**
      - A training run on a silently empty set would publish a worse head; the trainer
        must stop instead.

    **What it tests:**
      - ``list_objects`` raising ``OSError`` surfaces as ``AppError(UNAVAILABLE)``
    """
    storage, mock = _mock_storage()
    mock.list_objects = AsyncMock(side_effect=OSError("reset"))
    reader = ObjectStoreRoutingSampleSource(storage, _LAYOUT)

    with pytest.raises(AppError) as raised:
        _ = await reader.read(since=_DAY, until=_DAY, sources=frozenset(SampleSource))

    assert raised.value.code == ErrorCode.UNAVAILABLE


@pytest.mark.asyncio
async def test_factories_build_the_object_store_kind_and_refuse_bad_config() -> None:
    """Test the sink and reader factories for the ``object_store`` kind.

    **Why this test is important:**
      - A composition root selects the kind from config; a missing bucket or storage
        must fail at boot, not on the first label.

    **What it tests:**
      - ``object_store`` with storage and a bucket builds the object-store sink and
        reader; without storage, or without a bucket, or an unknown kind, raises
        ``INVALID_INPUT``; ``noop`` builds a reader that finds nothing
    """
    storage = InMemoryStorageClient()
    raw = {"kind": RoutingSampleSinkKind.OBJECT_STORE, "bucket": _BUCKET}

    sink = routing_sample_sink_from_config(raw, storage=storage)
    reader = routing_sample_source_from_config(raw, storage=storage)
    empty = routing_sample_source_from_config({"kind": "noop"})

    assert isinstance(sink, ObjectStoreRoutingSampleSink)
    assert isinstance(reader, ObjectStoreRoutingSampleSource)
    assert await empty.read(since=_DAY, until=_DAY, sources=frozenset(SampleSource)) == []
    for bad, store in (
        (raw, None),
        ({"kind": "object_store"}, storage),
        ({"kind": "kafka"}, storage),
    ):
        with pytest.raises(AppError) as raised:
            _ = routing_sample_sink_from_config(bad, storage=store)
        assert raised.value.code == ErrorCode.INVALID_INPUT
