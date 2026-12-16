package unit_test

import (
	"context"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/workflows/outbox"
)

const (
	// relayLogMsgRetried is the warn line a committed retry logs.
	relayLogMsgRetried = "outbox relay: delivery failed, retry scheduled"

	// relayLogMsgParked is the error line a committed park logs.
	relayLogMsgParked = "outbox relay: delivery failed, row parked"

	// relayLogPayloadText stands in for document text a sink error can quote.
	relayLogPayloadText = "the quarterly figures stay confidential"

	// relayLogMaxAttempts is the lane's attempt cap in the logging tests.
	relayLogMaxAttempts = 3

	// relayLogYoungAttempt is the attempt a retried row is on.
	relayLogYoungAttempt = 2

	// relayLogRetryDelay is the backoff for attempt 2 with a one-second base and no
	// jitter.
	relayLogRetryDelay = 4 * time.Second

	// relayLogSendBatch is the send batch of the logging tests.
	relayLogSendBatch = 10

	// relayLogKeyOutboxID is the row-id log key.
	relayLogKeyOutboxID = "outbox_id"

	// relayLogKeyAttempt is the attempt log key.
	relayLogKeyAttempt = "attempt"

	// relayLogKeyMaxAttempts is the attempt-cap log key.
	relayLogKeyMaxAttempts = "max_attempts"

	// relayLogKeyErrorCode is the error-code log key.
	relayLogKeyErrorCode = "error_code"

	// relayLogKeyNext is the next-attempt log key.
	relayLogKeyNext = "next_attempt_at"

	// relayLogKeyReason is the park-reason log key.
	relayLogKeyReason = "reason"
)

// identityJitter is a relay option that applies no jitter, so a retry's next
// attempt time is exact.
func identityJitter() outbox.Option {
	return outbox.WithJitter(func(d time.Duration) time.Duration { return d })
}

// logCapture records every value handed to a logger mock.
type logCapture struct {
	// values holds every logged message and key/value argument.
	values []any
	// mu guards values; finalizes of one chunk log from one goroutine, but the
	// capture does not rely on it.
	mu sync.Mutex
}

// record appends msg and its key/values.
func (c *logCapture) record(msg string, keysAndValues ...any) {
	c.mu.Lock()
	defer c.mu.Unlock()

	c.values = append(c.values, msg)
	c.values = append(c.values, keysAndValues...)
}

// leaks reports a logged value whose text contains needle.
func (c *logCapture) leaks(needle string) bool {
	c.mu.Lock()
	defer c.mu.Unlock()

	for _, v := range c.values {
		if strings.Contains(fmt.Sprint(v), needle) {
			return true
		}
	}

	return false
}

// relayLogFinalizedRows is how many rows the mixed batch finalizes (one retry, one
// park), so how many times the relay asks for a context logger.
const relayLogFinalizedRows = 2

// TestRelay_LogsRetryAtWarnAndParkAtErrorWithoutTheErrorText tests the relay's
// failure log lines.
//
// Why this test is important:
//   - An operator's first runbook step greps the relay's log; a retry or park that
//     writes no line leaves the incident blind
//   - A sink error can quote the payload, so the line must carry only the error code
//
// What it tests:
//   - a row on attempt 2 of 3 whose send fails logs one warn line with the lane, row
//     id, attempt, attempt cap, error code UNAVAILABLE and the exact next attempt time
//   - a row on attempt 3 of 3 logs one error line with reason attempts_exhausted
//   - no logged value contains the send error's text
func TestRelay_LogsRetryAtWarnAndParkAtErrorWithoutTheErrorText(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	store := mocks.NewMockOutboxStore(ctrl)
	sink := mocks.NewMockOutboxSink(ctrl)
	logger := mocks.NewMockLogger(ctrl)
	young := outboxRecords(1, relayLogYoungAttempt)[0]
	exhausted := outboxRecords(1, relayLogMaxAttempts)[0]
	recs := []types.OutboxRecord{young, exhausted}
	sendErr := apperr.New(apperr.CodeUnavailable, "sink refused: "+relayLogPayloadText)
	next := relayNow().Add(relayLogRetryDelay)
	logged := new(logCapture)

	store.EXPECT().Claim(gomock.Any(), textAudit, 0, batchSize).Return(recs, nil)
	sink.EXPECT().Send(gomock.Any(), recs).Return([]error{sendErr, sendErr})
	store.EXPECT().Retry(gomock.Any(), young.ID, next, sendErr.Error()).Return(nil)
	store.EXPECT().Park(gomock.Any(), exhausted.ID, sendErr.Error()).Return(nil)

	logger.EXPECT().WithContext(gomock.Any()).Return(logger).Times(relayLogFinalizedRows)
	logger.EXPECT().
		Warn(relayLogMsgRetried,
			textLane, textAudit,
			relayLogKeyOutboxID, young.ID.String(),
			relayLogKeyAttempt, relayLogYoungAttempt,
			relayLogKeyMaxAttempts, relayLogMaxAttempts,
			relayLogKeyErrorCode, string(apperr.CodeUnavailable),
			relayLogKeyNext, next,
		).
		Do(logged.record).
		Times(1)
	logger.EXPECT().
		Error(relayLogMsgParked,
			textLane, textAudit,
			relayLogKeyOutboxID, exhausted.ID.String(),
			relayLogKeyAttempt, relayLogMaxAttempts,
			relayLogKeyMaxAttempts, relayLogMaxAttempts,
			relayLogKeyErrorCode, string(apperr.CodeUnavailable),
			relayLogKeyReason, "attempts_exhausted",
		).
		Do(logged.record).
		Times(1)

	relay := outbox.NewRelay(
		new(relayConfig(relayLogSendBatch, 1, relayLogMaxAttempts)),
		relayTx(t), store, sink, logger, nil, nil,
		fixedClock(), identityJitter(),
	)

	require.NoError(t, relay.RunOnce(context.Background()))
	assert.False(t, logged.leaks(relayLogPayloadText), "a log line leaked the error text")
}

// TestRelay_LogsOutcomesOnlyOnceTheyCommit tests when the relay logs, and when not.
//
// Why this test is important:
//   - A line for a write that rolled back reports an outcome that never happened
//   - A delivered row is the common case and must not add log volume
//
// What it tests:
//   - a permanent failure under ParkOnPermanent on attempt 1 logs one error line with
//     reason permanent_error and error code INVALID_INPUT
//   - a delivered row logs nothing
//   - a retry whose finalize fails logs nothing, and RunOnce returns the coded error
//   - a nil logger with a failed send runs without a panic
func TestRelay_LogsOutcomesOnlyOnceTheyCommit(t *testing.T) {
	t.Parallel()

	t.Run("permanent park", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		store := mocks.NewMockOutboxStore(ctrl)
		sink := mocks.NewMockOutboxSink(ctrl)
		logger := mocks.NewMockLogger(ctrl)
		rec := outboxRecords(1, 1)[0]
		reject := apperr.New(apperr.CodeInvalidInput, "malformed payload")

		store.EXPECT().Claim(gomock.Any(), textAudit, 0, batchSize).
			Return([]types.OutboxRecord{rec}, nil)
		sink.EXPECT().Send(gomock.Any(), gomock.Any()).Return([]error{reject})
		store.EXPECT().Park(gomock.Any(), rec.ID, reject.Error()).Return(nil)
		logger.EXPECT().WithContext(gomock.Any()).Return(logger)
		logger.EXPECT().
			Error(relayLogMsgParked,
				textLane, textAudit,
				relayLogKeyOutboxID, rec.ID.String(),
				relayLogKeyAttempt, 1,
				relayLogKeyMaxAttempts, relayLogMaxAttempts,
				relayLogKeyErrorCode, string(apperr.CodeInvalidInput),
				relayLogKeyReason, "permanent_error",
			).
			Times(1)

		cfg := relayConfig(relayLogSendBatch, 1, relayLogMaxAttempts)

		cfg.ParkOnPermanent = true

		relay := outbox.NewRelay(
			&cfg, relayTx(t), store, sink, logger, nil, nil, fixedClock(),
		)
		require.NoError(t, relay.RunOnce(context.Background()))
	})

	t.Run("delivered", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		store := mocks.NewMockOutboxStore(ctrl)
		sink := mocks.NewMockOutboxSink(ctrl)
		rec := outboxRecords(1, 1)[0]

		store.EXPECT().Claim(gomock.Any(), textAudit, 0, batchSize).
			Return([]types.OutboxRecord{rec}, nil)
		sink.EXPECT().Send(gomock.Any(), gomock.Any()).Return([]error{nil})
		store.EXPECT().MarkSent(gomock.Any(), rec.ID).Return(nil)

		relay := outbox.NewRelay(
			new(relayConfig(relayLogSendBatch, 1, relayLogMaxAttempts)),
			relayTx(t), store, sink, mocks.NewMockLogger(ctrl), nil, nil, fixedClock(),
		)
		require.NoError(t, relay.RunOnce(context.Background()))
	})

	testRelayLogsOutcomesRolledBackAndNilLogger(t)
}

// testRelayLogsOutcomesRolledBackAndNilLogger continues
// TestRelay_LogsOutcomesOnlyOnceTheyCommit: a rolled-back retry and a nil logger.
func testRelayLogsOutcomesRolledBackAndNilLogger(t *testing.T) {
	t.Helper()

	outage := apperr.New(apperr.CodeUnavailable, "queue down")

	t.Run("rolled back retry", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		store := mocks.NewMockOutboxStore(ctrl)
		sink := mocks.NewMockOutboxSink(ctrl)
		rec := outboxRecords(1, 1)[0]
		dbDown := apperr.New(apperr.CodeUnavailable, "db down")

		store.EXPECT().Claim(gomock.Any(), textAudit, 0, batchSize).
			Return([]types.OutboxRecord{rec}, nil)
		sink.EXPECT().Send(gomock.Any(), gomock.Any()).Return([]error{outage})
		store.EXPECT().
			Retry(gomock.Any(), rec.ID, gomock.Any(), outage.Error()).
			Return(dbDown)

		relay := outbox.NewRelay(
			new(relayConfig(relayLogSendBatch, 1, relayLogMaxAttempts)),
			relayTx(t), store, sink, mocks.NewMockLogger(ctrl), nil, nil, fixedClock(),
		)
		err := relay.RunOnce(context.Background())
		require.Error(t, err)
		assert.Equal(t, apperr.CodeUnavailable, apperr.Code(err))
	})

	t.Run("nil logger", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		store := mocks.NewMockOutboxStore(ctrl)
		sink := mocks.NewMockOutboxSink(ctrl)
		rec := outboxRecords(1, 1)[0]

		store.EXPECT().Claim(gomock.Any(), textAudit, 0, batchSize).
			Return([]types.OutboxRecord{rec}, nil)
		sink.EXPECT().Send(gomock.Any(), gomock.Any()).Return([]error{outage})
		store.EXPECT().
			Retry(gomock.Any(), rec.ID, gomock.Any(), outage.Error()).
			Return(nil)

		relay := outbox.NewRelay(
			new(relayConfig(relayLogSendBatch, 1, relayLogMaxAttempts)),
			relayTx(t), store, sink, nil, nil, nil, fixedClock(),
		)
		require.NoError(t, relay.RunOnce(context.Background()))
	})
}
