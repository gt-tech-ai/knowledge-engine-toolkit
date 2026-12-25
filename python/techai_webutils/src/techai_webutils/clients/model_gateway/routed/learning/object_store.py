"""The ``object_store`` training-sample sink and reader.

The sink keeps the teacher's, the replay's and the cold-start generator's labels as JSON
lines in object storage, one file per flushed batch under
``<prefix>/samples/date=<UTC day>/source=<source>/<uuid>.jsonl``. A ``teacher`` sample
whose tenant has not opted in is dropped before it is buffered (counted ``opted_out``),
so it never reaches the store. Batches flush when ``batch_size`` samples are buffered and
on ``aclose``; a full buffer drops its oldest sample (``dropped``). A failed upload is
logged with its code and counted (``error``), and the batch is lost: the sink runs on the
Overlord's background queue and must never raise. Retention is the bucket's lifecycle
rule on the ``samples/`` prefix, not code.

The reader lists each day's partition for each requested source and parses every line;
an unreadable line is skipped and counted (``unreadable``), and a store that cannot be
listed or read raises ``AppError(UNAVAILABLE)``.
"""

from __future__ import annotations

import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, final, override

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.interfaces.routing import (
    RoutingSampleSink,
    RoutingSampleSource,
)
from techai_webutils.core.types.route_classifier import RoutingSample, SampleSource
from techai_webutils.foundation.logger.logger import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import date

    from techai_webutils.core.interfaces.metrics import MetricCounter
    from techai_webutils.core.interfaces.storage import StorageClient

SAMPLE_SINK_METRIC = "routed_sample_sink_total"
"""The counter of sample results by ``result`` (``accepted``, ``opted_out``,
``dropped``, ``written``, ``error``, ``unreadable``)."""

_CONTENT_TYPE = "application/x-ndjson"
"""The stored batch's MIME type."""


@dataclass(frozen=True, slots=True)
class SampleStoreSettings:
    """Where the samples live and how the sink batches them."""

    bucket: str
    """The training bucket."""
    prefix: str = ""
    """The key prefix the samples live under."""
    batch_size: int = 100
    """Samples buffered before a flush."""
    max_buffer: int = 10_000
    """Samples held at most; a full buffer drops its oldest."""


def samples_root(prefix: str) -> str:
    """Return the key prefix every sample file lives under.

    Args:
        prefix: The configured prefix (may be empty, with or without a trailing ``/``).

    Returns:
        ``<prefix>/samples`` (``samples`` when the prefix is empty).

    """
    base = prefix.strip("/")
    return f"{base}/samples" if base else "samples"


def _partition(root: str, day: date, source: str) -> str:
    """Return the key prefix of one day's samples from one source.

    Args:
        root: ``samples_root(prefix)``.
        day: The UTC day.
        source: The sample source.

    Returns:
        ``<root>/date=<YYYY-MM-DD>/source=<source>/``.

    """
    return f"{root}/date={day.isoformat()}/source={source}/"


def _utc_now() -> datetime:
    """Return the current UTC time.

    Returns:
        The current UTC time.

    """
    return datetime.now(UTC)


@final
class ObjectStoreRoutingSampleSink(RoutingSampleSink):
    """Batches training samples into partitioned JSON-lines files in object storage."""

    def __init__(
        self,
        storage: StorageClient,
        settings: SampleStoreSettings,
        *,
        counter: MetricCounter | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        """Bind the store, the layout and the buffer bounds.

        Args:
            storage: Where batches are written.
            settings: The bucket, prefix and buffer bounds.
            counter: ``routed_sample_sink_total``; ``None`` counts nothing.
            clock: Stamps samples published without a time.

        """
        self._storage = storage
        self._bucket = settings.bucket
        self._root = samples_root(settings.prefix)
        self._batch_size = max(1, settings.batch_size)
        self._buffer: deque[RoutingSample] = deque()
        self._max_buffer = max(1, settings.max_buffer)
        self._counter = counter
        self._clock = clock
        self._logger = get_logger("routed.sample_sink")

    @override
    async def publish(self, sample: RoutingSample) -> None:
        """Buffer ``sample`` unless its tenant did not opt in; flush a full batch.

        Args:
            sample: The label.

        """
        if sample.source == SampleSource.TEACHER and not sample.contribute:
            self._count("opted_out")
            return
        if sample.created_at is None:
            sample = replace(sample, created_at=self._clock())
        if len(self._buffer) >= self._max_buffer:
            _ = self._buffer.popleft()
            self._count("dropped")
        self._buffer.append(sample)
        self._count("accepted")
        if len(self._buffer) >= self._batch_size:
            await self.flush()

    async def flush(self) -> None:
        """Write every buffered sample, one file per (day, source); never raises."""
        batch = list(self._buffer)
        self._buffer.clear()
        groups: defaultdict[tuple[date, str], list[RoutingSample]] = defaultdict(list)
        for sample in batch:
            stamp = sample.created_at or self._clock()
            groups[stamp.astimezone(UTC).date(), str(sample.source)].append(sample)
        for (day, source), samples in groups.items():
            key = f"{_partition(self._root, day, source)}{uuid.uuid4().hex}.jsonl"
            body = b"\n".join(s.to_json() for s in samples) + b"\n"
            try:
                await self._storage.upload(self._bucket, key, body, _CONTENT_TYPE)
            except Exception as exc:  # the sink never raises: any failure loses the batch
                code = exc.code if isinstance(exc, AppError) else ErrorCode.UNAVAILABLE
                self._logger.warning(
                    "sample batch lost",
                    error_code=str(code),
                    samples=len(samples),
                    exc_info=True,
                )
                self._count("error")
                continue
            self._count("written", len(samples))

    async def aclose(self) -> None:
        """Flush what is buffered."""
        await self.flush()

    def _count(self, result: str, value: int = 1) -> None:
        """Count ``value`` samples under ``result``.

        Args:
            result: The outcome label.
            value: How many samples.

        """
        if self._counter is not None:
            self._counter.inc(float(value), result=result)


@final
class ObjectStoreRoutingSampleSource(RoutingSampleSource):
    """Reads the samples ``ObjectStoreRoutingSampleSink`` wrote, by day and source."""

    def __init__(
        self,
        storage: StorageClient,
        settings: SampleStoreSettings,
        *,
        counter: MetricCounter | None = None,
    ) -> None:
        """Bind the store and the layout.

        Args:
            storage: Where the batches are.
            settings: The bucket and prefix (the buffer bounds are the sink's).
            counter: Counts ``unreadable`` lines; ``None`` counts nothing.

        """
        self._storage = storage
        self._bucket = settings.bucket
        self._root = samples_root(settings.prefix)
        self._counter = counter

    @override
    async def read(
        self, *, since: date, until: date, sources: frozenset[str]
    ) -> list[RoutingSample]:
        """Return the samples published on the days ``since``..``until``.

        A store that cannot be listed or read raises ``AppError(UNAVAILABLE)`` from the
        partition read.

        Args:
            since: The first UTC day.
            until: The last UTC day.
            sources: The sample sources to read.

        Returns:
            The samples, in day, source and file order.

        """
        samples: list[RoutingSample] = []
        day = since
        while day <= until:
            for source in sorted(sources):
                samples.extend(await self._partition(_partition(self._root, day, source)))
            day += timedelta(days=1)
        return samples

    async def _partition(self, prefix: str) -> list[RoutingSample]:
        """Return every readable sample under one partition.

        Args:
            prefix: The partition's key prefix.

        Returns:
            Its samples.

        Raises:
            AppError: ``UNAVAILABLE`` when the store fails.

        """
        try:
            objects = await self._storage.list_objects(self._bucket, prefix)
            bodies = [
                await self._storage.download(self._bucket, obj.key)
                for obj in sorted(objects, key=lambda o: o.key)
            ]
        except Exception as exc:
            msg = f"training samples under {prefix!r} could not be read"
            raise AppError(ErrorCode.UNAVAILABLE, msg) from exc
        samples: list[RoutingSample] = []
        for body in bodies:
            for line in body.splitlines():
                if not line.strip():
                    continue
                try:
                    samples.append(RoutingSample.from_json(line))
                except AppError:
                    if self._counter is not None:
                        self._counter.inc(result="unreadable")
        return samples
