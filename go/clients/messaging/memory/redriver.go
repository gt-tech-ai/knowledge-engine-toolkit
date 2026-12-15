package memory

import (
	"context"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
)

// Compile-time interface assertion.
var _ interfaces.DeadLetterRedriver = (*Redriver)(nil)

// Redriver moves a Broker topic's buffered messages onto another topic: the in-process
// stand-in for a broker's dead-letter redrive. The move is synchronous, so every report
// is RedriveCompleted.
type Redriver struct {
	// broker holds the DLQ and source topics.
	broker *Broker
}

// NewRedriver redrives topics on broker.
func NewRedriver(broker *Broker) *Redriver {
	return &Redriver{broker: broker}
}

// Redrive moves every message buffered on dlq to source, in order, without blocking:
// a message the source has no room for stays on dlq and is counted as Remaining. An
// empty dlq or source name is CodeInvalidInput.
func (r *Redriver) Redrive(
	_ context.Context,
	dlq, source string,
) (interfaces.RedriveReport, error) {
	if dlq == "" || source == "" {
		return interfaces.RedriveReport{}, apperr.New(
			apperr.CodeInvalidInput,
			"memory redrive: a dead-letter queue and a source queue are required",
		)
	}

	from, target := r.broker.topic(dlq), r.broker.topic(source)

	var moved int64

	for len(target) < cap(target) {
		select {
		case msg := <-from:
			target <- msg

			moved++
		default:
			return completed(moved, from), nil
		}
	}

	return completed(moved, from), nil
}

// completed reports a finished move of moved messages, with what is left on from.
func completed(
	moved int64,
	from chan *interfaces.Message,
) interfaces.RedriveReport {
	return interfaces.RedriveReport{
		State:     interfaces.RedriveCompleted,
		Moved:     moved,
		Remaining: int64(len(from)),
	}
}
