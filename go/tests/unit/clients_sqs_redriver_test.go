package unit_test

import (
	"context"
	"testing"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	awssqs "github.com/aws/aws-sdk-go-v2/service/sqs"
	sqstypes "github.com/aws/aws-sdk-go-v2/service/sqs/types"
	"github.com/aws/smithy-go/middleware"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/messaging/sqs"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

const (
	// redriveDLQ and redriveSource are the queue names every redrive case uses.
	redriveDLQ    = "facts-dlq"
	redriveSource = "facts"
	// redriveDLQArn and redriveSourceArn are their ARNs.
	redriveDLQArn    = "arn:aws:sqs:us-east-1:000000000000:facts-dlq"
	redriveSourceArn = "arn:aws:sqs:us-east-1:000000000000:facts"
	// emptyDepth is an SQS count attribute of zero.
	emptyDepth = "0"
	// twoMoved, threeMoved and fiveMoved are the message counts the cases move.
	twoMoved   = 2
	threeMoved = 3
	fiveMoved  = 5
	// redriveRate is the move rate, in messages per second, the redriver is built with.
	redriveRate = 50
)

// moveTasks is one ListMessageMoveTasks answer, newest first.
type moveTasks = []sqstypes.ListMessageMoveTasksResultEntry

// redriveTask is one ListMessageMoveTasks entry.
func redriveTask(
	status string,
	moved int64,
	toMove *int64,
) sqstypes.ListMessageMoveTasksResultEntry {
	return sqstypes.ListMessageMoveTasksResultEntry{
		ApproximateNumberOfMessagesMoved:  moved,
		ApproximateNumberOfMessagesToMove: toMove,
		DestinationArn:                    aws.String(redriveSourceArn),
		FailureReason:                     nil,
		MaxNumberOfMessagesPerSecond:      nil,
		SourceArn:                         aws.String(redriveDLQArn),
		StartedTimestamp:                  1,
		Status:                            aws.String(status),
		TaskHandle:                        nil,
	}
}

// redriveFixture is a MockRedriveAPI whose two queues resolve, and whose DLQ reports
// the depths in dlqDepths, one per GetQueueAttributes call (the last repeats).
type redriveFixture struct {
	api       *mocks.MockRedriveAPI
	dlqDepths []string
}

// newRedriveFixture builds the fixture; the DLQ's depth reads follow dlqDepths.
func newRedriveFixture(t *testing.T, dlqDepths ...string) *redriveFixture {
	t.Helper()

	fixture := &redriveFixture{
		api:       mocks.NewMockRedriveAPI(gomock.NewController(t)),
		dlqDepths: dlqDepths,
	}

	fixture.api.EXPECT().GetQueueUrl(gomock.Any(), gomock.Any()).DoAndReturn(
		func(
			_ context.Context,
			in *awssqs.GetQueueUrlInput,
			_ ...func(*awssqs.Options),
		) (*awssqs.GetQueueUrlOutput, error) {
			return &awssqs.GetQueueUrlOutput{
				QueueUrl:       aws.String("http://q/" + aws.ToString(in.QueueName)),
				ResultMetadata: middleware.Metadata{},
			}, nil
		}).AnyTimes()

	fixture.api.EXPECT().GetQueueAttributes(gomock.Any(), gomock.Any()).DoAndReturn(
		func(
			_ context.Context,
			in *awssqs.GetQueueAttributesInput,
			_ ...func(*awssqs.Options),
		) (*awssqs.GetQueueAttributesOutput, error) {
			if aws.ToString(in.QueueUrl) == "http://q/"+redriveSource {
				return attributes(redriveSourceArn, emptyDepth), nil
			}

			depth := fixture.dlqDepths[0]
			if len(fixture.dlqDepths) > 1 {
				fixture.dlqDepths = fixture.dlqDepths[1:]
			}

			return attributes(redriveDLQArn, depth), nil
		}).AnyTimes()

	return fixture
}

// attributes is a GetQueueAttributes answer: the ARN, depth visible and none in flight.
func attributes(arn, depth string) *awssqs.GetQueueAttributesOutput {
	return &awssqs.GetQueueAttributesOutput{
		Attributes: map[string]string{
			string(sqstypes.QueueAttributeNameQueueArn):                              arn,
			string(sqstypes.QueueAttributeNameApproximateNumberOfMessages):           depth,
			string(sqstypes.QueueAttributeNameApproximateNumberOfMessagesNotVisible): emptyDepth,
		},
		ResultMetadata: middleware.Metadata{},
	}
}

// listing answers ListMessageMoveTasks with entries, one script step per call (the
// last repeats).
func (fixture *redriveFixture) listing(steps ...moveTasks) {
	fixture.api.EXPECT().ListMessageMoveTasks(gomock.Any(), gomock.Any()).DoAndReturn(
		func(
			_ context.Context,
			in *awssqs.ListMessageMoveTasksInput,
			_ ...func(*awssqs.Options),
		) (*awssqs.ListMessageMoveTasksOutput, error) {
			if aws.ToString(in.SourceArn) != redriveDLQArn {
				return nil, apperr.Sentinel("listed the wrong source")
			}

			step := steps[0]
			if len(steps) > 1 {
				steps = steps[1:]
			}

			return &awssqs.ListMessageMoveTasksOutput{
				Results:        step,
				ResultMetadata: middleware.Metadata{},
			}, nil
		}).AnyTimes()
}

// started is StartMessageMoveTask's answer.
func started() *awssqs.StartMessageMoveTaskOutput {
	return &awssqs.StartMessageMoveTaskOutput{
		TaskHandle:     aws.String("h"),
		ResultMetadata: middleware.Metadata{},
	}
}

// expectStart accepts one StartMessageMoveTask call of any input.
func (fixture *redriveFixture) expectStart() {
	fixture.api.EXPECT().
		StartMessageMoveTask(gomock.Any(), gomock.Any()).
		Return(started(), nil)
}

// redriveReport is the report Redrive returns.
func redriveReport(
	state interfaces.RedriveState,
	moved, remaining int64,
) interfaces.RedriveReport {
	return interfaces.RedriveReport{State: state, Moved: moved, Remaining: remaining}
}

// run redrives the suite's DLQ to its source, waiting at most timeout.
func (fixture *redriveFixture) run(
	t *testing.T,
	timeout time.Duration,
) (interfaces.RedriveReport, error) {
	t.Helper()

	return fixture.redriver(t, timeout).Redrive(t.Context(), redriveDLQ, redriveSource)
}

// redriver builds the SQS redriver over the fixture with a fast poll.
func (fixture *redriveFixture) redriver(
	t *testing.T,
	timeout time.Duration,
) *sqs.Redriver {
	t.Helper()

	redriver, err := sqs.NewRedriver(t.Context(), &sqs.RedriverConfig{
		API:             fixture.api,
		AWSRegion:       "",
		Endpoint:        "",
		AccessKeyID:     "",
		SecretAccessKey: "",
		MaxPerSecond:    redriveRate,
		PollInterval:    time.Millisecond,
		Timeout:         timeout,
	})
	require.NoError(t, err)

	return redriver
}

// TestSQSRedriver_StartsNoTaskOnAnEmptyDLQ tests the empty case.
//
// Why this test is important:
//   - An operator runs a redrive to be sure a DLQ is drained; on an empty DLQ it must
//     report zero and start nothing, not leave a no-op task in the queue's history.
//
// What it tests:
//   - with both depths 0, Redrive reports 0 moved, 0 left, completed, and never lists
//     or starts a move task (the mock refuses any such call).
func TestSQSRedriver_StartsNoTaskOnAnEmptyDLQ(t *testing.T) {
	t.Parallel()

	fixture := newRedriveFixture(t, emptyDepth)

	report, err := fixture.run(t, time.Second)
	require.NoError(t, err)
	require.Equal(t, redriveReport(interfaces.RedriveCompleted, 0, 0), report)
}

// TestSQSRedriver_StartsATaskToTheNamedSourceAndReportsIt tests a full move.
//
// Why this test is important:
//   - SQS returns a message to its origin without a destination only when SQS itself
//     dead-lettered it; a message sent straight to the DLQ would fail the task. The
//     destination must always be explicit, and the rate must reach the task.
//
// What it tests:
//   - the start names the DLQ's ARN as source, the source queue's ARN as destination and
//     the configured rate; the completed task reports 3 moved and the DLQ's depth after
//     the move (0) as left.
func TestSQSRedriver_StartsATaskToTheNamedSourceAndReportsIt(t *testing.T) {
	t.Parallel()

	fixture := newRedriveFixture(t, "3", emptyDepth)
	fixture.listing(nil, moveTasks{redriveTask("COMPLETED", threeMoved, nil)})

	want := &awssqs.StartMessageMoveTaskInput{
		SourceArn:                    aws.String(redriveDLQArn),
		DestinationArn:               aws.String(redriveSourceArn),
		MaxNumberOfMessagesPerSecond: aws.Int32(redriveRate),
	}
	fixture.api.EXPECT().StartMessageMoveTask(gomock.Any(), want).Return(started(), nil)

	report, err := fixture.run(t, time.Second)
	require.NoError(t, err)
	require.Equal(t, redriveReport(interfaces.RedriveCompleted, threeMoved, 0), report)
}

// TestSQSRedriver_FollowsAMoveAlreadyRunning tests the re-run case.
//
// Why this test is important:
//   - SQS allows one move task per source. An operator re-running after a timeout, or a
//     second operator, must follow the running move rather than fail or start another.
//
// What it tests:
//   - a RUNNING task is followed to COMPLETED and StartMessageMoveTask is never called.
func TestSQSRedriver_FollowsAMoveAlreadyRunning(t *testing.T) {
	t.Parallel()

	fixture := newRedriveFixture(t, "5", emptyDepth)
	fixture.listing(
		moveTasks{redriveTask("RUNNING", twoMoved, aws.Int64(threeMoved))},
		moveTasks{redriveTask("COMPLETED", fiveMoved, nil)},
	)

	report, err := fixture.run(t, time.Second)
	require.NoError(t, err)
	require.Equal(t, redriveReport(interfaces.RedriveCompleted, fiveMoved, 0), report)
}

// TestSQSRedriver_WaitsOutACancellingMoveBeforeStarting tests the cancelling case.
//
// Why this test is important:
//   - A CANCELLING task still blocks a new start; starting at once would fail.
//
// What it tests:
//   - a CANCELLING task is polled until CANCELLED, then a new move starts and completes.
func TestSQSRedriver_WaitsOutACancellingMoveBeforeStarting(t *testing.T) {
	t.Parallel()

	fixture := newRedriveFixture(t, "2", emptyDepth)
	fixture.listing(
		moveTasks{redriveTask("CANCELLING", 0, nil)},
		moveTasks{redriveTask("CANCELLED", 0, nil)},
		moveTasks{redriveTask("COMPLETED", twoMoved, nil)},
	)
	fixture.expectStart()

	report, err := fixture.run(t, time.Second)
	require.NoError(t, err)
	require.Equal(t, redriveReport(interfaces.RedriveCompleted, twoMoved, 0), report)
}

// TestSQSRedriver_ReportsARunningMoveWhenItsWaitEnds tests the timeout case.
//
// Why this test is important:
//   - A large move can outlast the wait; the move keeps going inside SQS, so the caller
//     needs the progress so far and a state that says to come back, not an error.
//
// What it tests:
//   - a task still RUNNING at Timeout reports running, its moved count and its count
//     still to move, with a nil error.
func TestSQSRedriver_ReportsARunningMoveWhenItsWaitEnds(t *testing.T) {
	t.Parallel()

	fixture := newRedriveFixture(t, "3")
	fixture.listing(nil, moveTasks{redriveTask("RUNNING", 1, aws.Int64(twoMoved))})
	fixture.expectStart()

	report, err := fixture.run(t, 20*time.Millisecond)
	require.NoError(t, err)
	require.Equal(t, redriveReport(interfaces.RedriveRunning, 1, twoMoved), report)
}

// TestSQSRedriver_FailsWithTheBrokersReason tests the failed case.
//
// Why this test is important:
//   - A move SQS stopped (a deleted source, a key the caller cannot use) must surface as
//     an error carrying SQS's reason, or the operator cannot fix it.
//
// What it tests:
//   - a FAILED task is a CodeUpstream error whose message carries the FailureReason.
func TestSQSRedriver_FailsWithTheBrokersReason(t *testing.T) {
	t.Parallel()

	failed := redriveTask("FAILED", 0, nil)

	failed.FailureReason = aws.String("AWS.SimpleQueueService.NonExistentQueue")

	fixture := newRedriveFixture(t, "1")
	fixture.listing(nil, moveTasks{failed})
	fixture.expectStart()

	_, err := fixture.run(t, time.Second)
	require.True(t, apperr.Is(err, apperr.CodeUpstream), err)
	require.ErrorContains(t, err, "NonExistentQueue")
}

// TestSQSRedriver_RefusesAMissingQueue tests queue resolution.
//
// Why this test is important:
//   - A mistyped or never-created queue must be named as missing, not reported as an
//     outage the caller would retry.
//
// What it tests:
//   - GetQueueUrl's QueueDoesNotExist is CodeNotFound, and nothing else is called.
func TestSQSRedriver_RefusesAMissingQueue(t *testing.T) {
	t.Parallel()

	api := mocks.NewMockRedriveAPI(gomock.NewController(t))
	api.EXPECT().GetQueueUrl(gomock.Any(), gomock.Any()).
		Return(nil, &sqstypes.QueueDoesNotExist{
			Message:           aws.String("no such queue"),
			ErrorCodeOverride: nil,
		})

	redriver, err := sqs.NewRedriver(t.Context(), &sqs.RedriverConfig{
		API: api, AWSRegion: "", Endpoint: "", AccessKeyID: "", SecretAccessKey: "",
		MaxPerSecond: 0, PollInterval: 0, Timeout: 0,
	})
	require.NoError(t, err)

	_, err = redriver.Redrive(t.Context(), redriveDLQ, redriveSource)
	require.True(t, apperr.Is(err, apperr.CodeNotFound), err)
}
