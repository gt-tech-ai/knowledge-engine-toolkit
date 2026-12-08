"""Messaging interfaces for event publishing and consumption.

Mirrors Go's ``interfaces.MessagePublisher``, ``KeyedPublisher``, ``MessageConsumer``,
``MessageHandler``, and ``Message``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from techai_webutils.core.interfaces.lifecycle import ManagedResource


@dataclass
class Message:
    """A message received from a queue."""

    id: str
    """Broker-assigned message identifier, used to ack/delete the message after
    handling."""
    topic: str
    """The queue/topic the message was received from."""
    payload: bytes
    """The raw message body, deserialized by the handler."""
    metadata: dict[str, str] = field(default_factory=dict)
    """Message attributes carried alongside the payload (headers, correlation ids, and
    similar)."""
    timestamp: int = 0
    """Unix epoch time the message was published (0 when the broker reports none)."""
    delivery: int = 1
    """Which delivery of the message this is (1 = first), when the subscriber counts them
    (SQS: ``ApproximateReceiveCount``, read when ``DeliveryConfig.retry_backoff`` is set;
    memory: its own redelivery count); 1 otherwise."""


MessageHandler = Callable[[Message], Awaitable[None]]
"""Processes a single message. Raise to nack."""


class MessagePublisher(ManagedResource, ABC):
    """Publishes messages to a broker (SQS, etc.).

    Composes ``ManagedResource`` (ARCHITECTURE.md#interface-composition): the SQS backend
    owns an async client lifecycle, so ``new_messaging_from_config`` returns an async
    context manager.
    """

    @abstractmethod
    async def publish(self, topic: str, payload: bytes) -> None:
        """Send a message to the specified topic.

        Args:
            topic: The destination topic or queue.
            payload: The message body.

        """
        ...

    @abstractmethod
    async def publish_batch(self, topic: str, payloads: list[bytes]) -> None:
        """Send multiple messages to the specified topic.

        Args:
            topic: The destination topic or queue.
            payloads: The message bodies, in order.

        """
        ...


PARTITION_KEY_ATTRIBUTE = "partition_key"
"""The attribute (SQS) or metadata key (memory) a ``KeyedPublisher`` carries a message's
key in."""

MESSAGE_GROUP_METADATA = "message_group_id"
"""The metadata key the memory backend records a keyed message's group in (its
``group``, else its key); SQS sends the group as ``MessageGroupId`` instead."""


class KeyedPublisher(MessagePublisher, ABC):
    """A ``MessagePublisher`` that also attaches a partition key to each message.

    An opt-in capability (ARCHITECTURE.md#interface-composition), mirroring Go's
    ``interfaces.KeyedPublisher``: a broker that partitions by key (Kafka, Kinesis, SQS
    FIFO groups) orders messages per key, while SQS standard queues only carry the key as
    the ``partition_key`` attribute so a consumer can still read it. Redis Pub/Sub carries
    no attributes and does not implement it.

    A keyed message may also name a ``group``: the unit an SQS fair queue shares consumer
    capacity between (a tenant, so one tenant's backlog does not delay the others). A
    backend sends it only where it means something (SQS: to a topic in
    ``SQSConfig.fair_queues``, as ``MessageGroupId``), and a message without one is
    grouped by its key. Go's outbox sink groups the same way, by its ``FairQueues``
    (``clients/outbox/sqs``: a record's key, else its tenant).
    """

    @abstractmethod
    async def publish_keyed(
        self, topic: str, key: str, payload: bytes, *, group: str | None = None
    ) -> None:
        """Send ``payload`` to ``topic`` under ``key``.

        Args:
            topic: The destination topic or queue.
            key: The ordering key; messages with one key are delivered in order.
            payload: The message body.
            group: The message's fair-queue group; ``None`` groups it by ``key``.

        """
        ...

    @abstractmethod
    async def publish_batch_keyed(
        self,
        topic: str,
        items: list[tuple[str, bytes]],
        *,
        groups: Sequence[str | None] | None = None,
    ) -> None:
        """Send each ``(key, payload)`` item to ``topic`` under its own key, in order.

        Args:
            topic: The destination topic or queue.
            items: ``(key, payload)`` pairs, in order.
            groups: Each item's fair-queue group, parallel to ``items``; a ``None``
                entry, or no list, groups an item by its key.

        Raises:
            AppValueError: ``groups`` is not as long as ``items`` (``INVALID_INPUT``).

        """
        ...

    @property
    @abstractmethod
    def ordered_per_key(self) -> bool:
        """Whether messages that share a key are delivered in publish order.

        A consumer that needs per-key order checks this at startup rather than assuming
        it.
        """
        ...


class LeaseExtender(ABC):
    """A consumer capability: extend the lease on a message still being handled.

    A long handler calls ``extend`` on a heartbeat so the broker does not redeliver the
    message while it is in progress. SQS maps it to ``ChangeMessageVisibility``; a Kafka
    Kind would keep the poll loop inside ``max.poll.interval.ms``.
    """

    @abstractmethod
    async def extend(self, message: Message, seconds: float) -> None:
        """Keep ``message`` leased to this consumer for ``seconds`` more from now.

        Args:
            message: A message this consumer is handling.
            seconds: How much longer, from now, the message stays leased.

        """
        ...


class MessageConsumer(ManagedResource, ABC):
    """Consumes messages from a queue/topic.

    Composes ``ManagedResource`` (ARCHITECTURE.md#interface-composition): the SQS backend
    owns an async client lifecycle, so ``new_messaging_subscriber_from_config`` returns an
    async context manager.
    """

    @abstractmethod
    async def subscribe(self, topic: str, handler: MessageHandler) -> None:
        """Start consuming messages from the specified topic.

        Args:
            topic: The topic or queue to consume.
            handler: Called once per message; a raised error leaves the message for
                redelivery.

        """
        ...

    @abstractmethod
    async def close(self) -> None:
        """Stop the consumer gracefully."""
        ...
