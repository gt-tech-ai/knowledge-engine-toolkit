package unit_test

import (
	"context"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/client"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/messaging"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/messaging/memory"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/decorate"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

const (
	// memoryTopicBuffer is the memory broker's per-topic capacity (memory.topicBuffer).
	memoryTopicBuffer = 1024
	// memoryDLQ and memorySource are the topics the memory redrive cases move between.
	memoryDLQ    = "facts-dlq"
	memorySource = "facts"
	// fullDLQ and fullSource are the pair whose source has no room left.
	fullDLQ    = "full-dlq"
	fullSource = "full"
	// threeLetters and twoLetters are the dead-letter counts the cases move.
	threeLetters = 3
	twoLetters   = 2
)

// receiveN subscribes to topic on broker and returns the first count payloads, failing
// the test when they do not arrive within a second.
func receiveN(t *testing.T, broker *memory.Broker, topic string, count int) [][]byte {
	t.Helper()

	sub := memory.NewSubscriber(broker, new(client.Base))
	received := make(chan []byte, count)

	var handler interfaces.MessageHandler = func(
		_ context.Context,
		msg *interfaces.Message,
	) error {
		received <- msg.Payload

		return nil
	}

	go func() { _ = sub.Subscribe(context.Background(), topic, handler) }()

	got := make([][]byte, 0, count)
	for range count {
		select {
		case payload := <-received:
			got = append(got, payload)
		case <-time.After(time.Second):
			t.Fatalf("received %d of %d messages on %s", len(got), count, topic)
		}
	}

	require.NoError(t, sub.Close())

	return got
}

// TestMemoryRedriver_MovesTheDeadLettersBackToTheSource tests the in-process backend of
// the dead-letter redrive capability.
//
// Why this test is important:
//   - The memory kind is the messaging tier's default and the backend every no-infra
//     build and test runs. If it dropped, reordered or misreported dead letters, a
//     consumer's tests would pass against behavior SQS never has.
//
// What it tests:
//   - three dead letters move to the source in order and report Moved 3, Remaining 0,
//     completed; a second redrive of the now-empty DLQ reports 0, 0, completed.
func TestMemoryRedriver_MovesTheDeadLettersBackToTheSource(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	broker := memory.NewBroker()
	pub := memory.NewPublisher(broker)

	for _, body := range []string{"a", "b", "c"} {
		require.NoError(t, pub.Publish(ctx, memoryDLQ, []byte(body)))
	}

	redriver := memory.NewRedriver(broker)

	report, err := redriver.Redrive(ctx, memoryDLQ, memorySource)
	require.NoError(t, err)
	require.Equal(t, interfaces.RedriveReport{
		Moved: threeLetters, Remaining: 0, State: interfaces.RedriveCompleted,
	}, report)
	require.Equal(t,
		[][]byte{[]byte("a"), []byte("b"), []byte("c")},
		receiveN(t, broker, memorySource, threeLetters))

	again, err := redriver.Redrive(ctx, memoryDLQ, memorySource)
	require.NoError(t, err)
	require.Equal(t, interfaces.RedriveReport{
		Moved: 0, Remaining: 0, State: interfaces.RedriveCompleted,
	}, again)
}

// TestMemoryRedriver_ReportsWhatAFullSourceLeaves tests a redrive whose source has no
// room left.
//
// Why this test is important:
//   - A redrive must never lose or block on a dead letter: what it cannot move stays in
//     the DLQ and is reported as Remaining, so the operator knows to run it again.
//
// What it tests:
//   - with the source's buffer full, two dead letters stay put: Moved 0, Remaining 2.
func TestMemoryRedriver_ReportsWhatAFullSourceLeaves(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	broker := memory.NewBroker()
	pub := memory.NewPublisher(broker)

	for range memoryTopicBuffer {
		require.NoError(t, pub.Publish(ctx, fullSource, []byte("x")))
	}

	require.NoError(t, pub.Publish(ctx, fullDLQ, []byte("1")))
	require.NoError(t, pub.Publish(ctx, fullDLQ, []byte("2")))

	report, err := memory.NewRedriver(broker).Redrive(ctx, fullDLQ, fullSource)
	require.NoError(t, err)
	require.Equal(t, interfaces.RedriveReport{
		Moved: 0, Remaining: twoLetters, State: interfaces.RedriveCompleted,
	}, report)
}

// TestMemoryRedriver_RefusesAnEmptyQueueName tests the input check.
//
// Why this test is important:
//   - An empty name would silently create and drain a topic called "", which is never
//     what a caller meant; a coded refusal names the mistake.
//
// What it tests:
//   - an empty DLQ or source name is CodeInvalidInput.
func TestMemoryRedriver_RefusesAnEmptyQueueName(t *testing.T) {
	t.Parallel()

	redriver := memory.NewRedriver(memory.NewBroker())

	_, err := redriver.Redrive(context.Background(), "", memorySource)
	require.True(t, apperr.Is(err, apperr.CodeInvalidInput), err)

	_, err = redriver.Redrive(context.Background(), memoryDLQ, "")
	require.True(t, apperr.Is(err, apperr.CodeInvalidInput), err)
}

// TestNewRedriverFromConfig_BuildsEachKind tests the redriver factory.
//
// Why this test is important:
//   - A consumer selects the backend by Kind exactly as it selects a publisher; a
//     factory that silently fell back on an unknown kind, or offered Redis (which has no
//     dead-letter queue), would hide a configuration mistake until an operator needs it.
//
// What it tests:
//   - the default (memory) kind moves a DLQ through the decorated factory; the sqs kind
//     builds over an injected RedriveAPI with no network I/O; redis and an unknown kind
//     are CodeInvalidInput.
func TestNewRedriverFromConfig_BuildsEachKind(t *testing.T) {
	t.Parallel()

	ctx := t.Context()
	broker := memory.NewBroker()
	require.NoError(t, memory.NewPublisher(broker).Publish(ctx, "q-dlq", []byte("m")))

	deps := fixtures.BuildRef(func(row *messaging.RedriverDeps) {
		row.Broker = broker
		row.Decorations = fixtures.Decorations()
	})

	redriver, err := messaging.NewRedriverFromConfig(ctx, new(messaging.Config), deps)
	require.NoError(t, err)

	report, err := redriver.Redrive(ctx, "q-dlq", "q")
	require.NoError(t, err)
	require.Equal(t, int64(1), report.Moved)

	sqsDeps := fixtures.BuildRef(func(row *messaging.RedriverDeps) {
		row.RedriveAPI = mocks.NewMockRedriveAPI(gomock.NewController(t))
		row.Decorations = fixtures.Decorations()
	})

	_, err = messaging.NewRedriverFromConfig(ctx,
		fixtures.BuildRef(func(row *messaging.Config) { row.Kind = messaging.KindSQS }),
		sqsDeps)
	require.NoError(t, err)

	for _, kind := range []client.Kind{messaging.KindRedis, "kafka"} {
		_, err = messaging.NewRedriverFromConfig(ctx,
			fixtures.BuildRef(func(row *messaging.Config) { row.Kind = kind }), deps)
		require.True(t, apperr.Is(err, apperr.CodeInvalidInput), kind)
	}
}

// TestDecorateRedriver_RetriesAndOutlastsTheClientTimeout tests the redriver's
// decoration.
//
// Why this test is important:
//   - Redrive waits for a move task for up to Redrive.Timeout, far longer than a client
//     operation's usual bound; a tier timeout shorter than that wait would cut every
//     large redrive. A transient failure must be retried, which is safe because a
//     retried Redrive follows the move a first attempt started.
//
// What it tests:
//   - with a 1 ms tier timeout and a 1 s Redrive.Timeout, a redrive that takes 20 ms
//     succeeds; a CodeUnavailable first attempt is retried and the second's report
//     returned.
func TestDecorateRedriver_RetriesAndOutlastsTheClientTimeout(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	inner := mocks.NewMockDeadLetterRedriver(ctrl)
	want := interfaces.RedriveReport{
		State: interfaces.RedriveCompleted, Moved: twoLetters, Remaining: 0,
	}

	gomock.InOrder(
		inner.EXPECT().Redrive(gomock.Any(), "d", "s").
			Return(stdx.Zero[interfaces.RedriveReport](),
				apperr.New(apperr.CodeUnavailable, "blip")),
		inner.EXPECT().Redrive(gomock.Any(), "d", "s").DoAndReturn(
			func(ctx context.Context, _, _ string) (interfaces.RedriveReport, error) {
				select {
				case <-time.After(20 * time.Millisecond):
					return want, nil
				case <-ctx.Done():
					return stdx.Zero[interfaces.RedriveReport](), ctx.Err()
				}
			}),
	)

	decs := decorate.Fixed(fixtures.BuildRef(func(row *decorate.Deps) {
		row.Retrier = countingRetrier(ctrl, 2)
		row.Timeout = time.Millisecond
	}))

	redriver, err := messaging.DecorateRedriver(inner, decs, "redrive",
		client.MinTimeout(time.Second))
	require.NoError(t, err)

	got, err := redriver.Redrive(t.Context(), "d", "s")
	require.NoError(t, err)
	require.Equal(t, want, got)
}
