package types

import (
	"hash/fnv"
	"time"

	"github.com/google/uuid"
)

// minHashPartitions is the fewest partitions that make hashing a key meaningful.
const minHashPartitions = 2

// OutboxRouteAttribute is the record attribute a routing sink reads to pick the
// record's destination (e.g. one queue per event type).
const OutboxRouteAttribute = "route"

// OutboxTraceParentAttribute is the record attribute holding the W3C traceparent of
// the request that wrote the record. The SQS sink sends it as the message's
// traceparent attribute, so the consumer's handler continues that request's trace
// across the outbox and the queue.
const OutboxTraceParentAttribute = "traceparent"

// OutboxTraceStateAttribute is the record attribute holding the W3C tracestate that
// accompanies OutboxTraceParentAttribute; the SQS sink sends it as the message's
// tracestate attribute.
const OutboxTraceStateAttribute = "tracestate"

// OutboxPartition is the relay partition of a record with key when a lane is split
// into partitions: fnv32a(key) mod partitions. It is the one definition every writer
// uses at insert (the engine's store, or a product's own INSERT), and the store never
// recomputes it on claim, so rows keep the partition they were written with.
// Partitions below 2 put every record in partition 0.
func OutboxPartition(key string, partitions int) int {
	if partitions < minHashPartitions {
		return 0
	}

	h := fnv.New32a()

	_, _ = h.Write([]byte(key)) // hash.Hash.Write never returns an error.
	// Widening both operands to int64 keeps every conversion lossless; the remainder is
	// below partitions, so it fits an int.
	return int(int64(h.Sum32()) % int64(partitions))
}

// OutboxRecord is one row of a transactional outbox: a message written in the
// same transaction as the business change it announces, later delivered to a
// sink by the outbox relay.
type OutboxRecord struct {
	// CreatedAt is when the row was written (the sink keys date partitions by it, in UTC).
	CreatedAt time.Time
	// Attributes carry sink-specific metadata (e.g. OutboxRouteAttribute for a
	// routing sink, "kms_key_id" for the S3 sink).
	Attributes map[string]string
	// Tenant is the owning tenant (organization) id.
	Tenant string
	// Lane names the outbox lane (one relay drains one lane).
	Lane string
	// Key is the record's ordering and partition key: the SQS sink's FIFO message
	// group id and partition_key attribute, the S3 sink's {key} object-key
	// placeholder, and the input of OutboxPartition ("" = none).
	Key string
	// Payload is the message body, delivered verbatim.
	Payload []byte
	// Attempts counts delivery attempts, including the one in progress after a claim.
	Attempts int
	// ID uniquely identifies the row.
	ID uuid.UUID
}

// OutboxWake is one hint that outbox rows were committed. It names the partition to
// drain, or every partition when the source cannot say (the payload had no partition, or
// notifications may have been missed while the waker was disconnected).
type OutboxWake struct {
	// Partition is the relay partition holding new rows; meaningful only when All is
	// false.
	Partition int
	// All asks the relay to drain every partition it owns.
	All bool
}

// OutboxStats is a point-in-time summary of one lane.
type OutboxStats struct {
	// OldestPending is the CreatedAt of the oldest undelivered, unparked row (zero when
	// none).
	OldestPending time.Time
	// Pending counts undelivered, unparked rows.
	Pending int
	// Parked counts rows that exhausted their attempts and await an operator.
	Parked int
	// Stranded counts the pending rows whose partition is at or above the store's
	// partition count (left behind by a lowered count): no relay claims them until
	// they are rewritten into range. Always 0 for an unpartitioned store.
	Stranded int
}
