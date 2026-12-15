package interfaces

import (
	"context"
)

// DeadLetterRedriver is a broker capability that moves a dead-letter queue's messages
// back to the queue they failed on, so an operator can replay them once their cause is
// fixed. It replays wholesale: every message in the DLQ, unfiltered, so it suits a queue
// whose consumer is idempotent (a redelivered message is a no-op) and whose dead
// letters are all worth retrying. It is Go-only (ARCHITECTURE.md, parity gaps) and an
// opt-in capability per ARCHITECTURE.md#interface-composition: a backend that cannot
// move messages between queues does not implement it.
type DeadLetterRedriver interface {
	// Redrive moves the messages in dlq to source and reports how many moved and how
	// many remain. A broker that moves asynchronously (SQS's message move task) is
	// waited on up to its configured bound; a move still going then is reported as
	// RedriveRunning with a nil error, and calling Redrive again follows the same move
	// instead of starting a second one.
	Redrive(ctx context.Context, dlq, source string) (RedriveReport, error)
}

// RedriveState is where a redrive stands when Redrive returns.
type RedriveState string

const (
	// RedriveCompleted means the move finished: every message the broker saw in the
	// DLQ when it started was moved, or none was waiting.
	RedriveCompleted RedriveState = "completed"

	// RedriveRunning means the move is still going when Redrive's wait ended; it
	// continues inside the broker.
	RedriveRunning RedriveState = "running"

	// RedriveFailed means the broker stopped the move on an error.
	RedriveFailed RedriveState = "failed"

	// RedriveCanceled means the move was cancelled before it finished.
	RedriveCanceled RedriveState = "canceled"
)

// RedriveReport is the outcome of one Redrive call. The counts are approximate where
// the broker's are (SQS reports approximate counts), never exact.
type RedriveReport struct {
	// State is where the move stands.
	State RedriveState

	// Moved is how many messages the move put back on the source.
	Moved int64

	// Remaining is how many messages are still in the DLQ: those the move has not
	// reached yet, those it could not move, and any that dead-lettered again since.
	Remaining int64
}
