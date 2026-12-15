package sqs

import (
	"context"
	"strconv"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	awssqs "github.com/aws/aws-sdk-go-v2/service/sqs"
	sqstypes "github.com/aws/aws-sdk-go-v2/service/sqs/types"
	smithy "github.com/aws/smithy-go"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
)

// Compile-time interface assertion.
var _ interfaces.DeadLetterRedriver = (*Redriver)(nil)

const (
	// DefaultRedrivePollInterval is how often Redrive reads a move task's progress when
	// RedriverConfig.PollInterval is unset.
	DefaultRedrivePollInterval = 2 * time.Second

	// DefaultRedriveTimeout is how long Redrive waits for a move task when
	// RedriverConfig.Timeout is unset.
	DefaultRedriveTimeout = 10 * time.Minute

	// taskRunning, taskCompleted, taskCancelling, taskCancelled and taskFailed are the
	// move-task statuses ListMessageMoveTasks reports.
	taskRunning    = "RUNNING"
	taskCompleted  = "COMPLETED"
	taskCancelling = "CANCELLING"
	taskCancelled  = "CANCELLED"
	taskFailed     = "FAILED"
)

// RedriverConfig configures a Redriver.
type RedriverConfig struct {
	// API is the SQS client; nil builds the real one from the fields below through
	// NewAWSClient, so the redriver and the publisher share one credential path.
	API RedriveAPI

	// AWSRegion is the region of the real client (empty: the SDK's chain).
	AWSRegion string

	// Endpoint overrides the service endpoint (ElasticMQ); empty uses AWS.
	Endpoint string

	// AccessKeyID and SecretAccessKey are static credentials for local dev; empty uses
	// the default credential chain.
	AccessKeyID string

	// SecretAccessKey pairs with AccessKeyID.
	SecretAccessKey string

	// MaxPerSecond caps how many messages a move task moves a second; 0 lets SQS pick
	// its maximum (500).
	MaxPerSecond int32

	// PollInterval is how often a move task's progress is read
	// (DefaultRedrivePollInterval when zero).
	PollInterval time.Duration

	// Timeout is how long Redrive waits for a move task before reporting it running
	// (DefaultRedriveTimeout when zero).
	Timeout time.Duration
}

// Redriver moves an SQS dead-letter queue's messages back to a source queue with SQS's
// own message move task, so the move runs inside SQS: the caller holds no message and
// an interrupted caller loses none. SQS runs one move task per DLQ at a time, so a
// Redrive that finds one running follows it instead of starting another, which also
// makes a retry safe.
type Redriver struct {
	// api is the SQS client.
	api RedriveAPI

	// maxPerSecond is the move rate passed to a new task (0: SQS's maximum).
	maxPerSecond int32

	// poll is how often progress is read.
	poll time.Duration

	// timeout bounds the wait for a task.
	timeout time.Duration
}

// NewRedriver builds a Redriver from cfg; ctx bounds loading the AWS config when no API
// is injected. cfg must not be nil.
func NewRedriver(ctx context.Context, cfgRef *RedriverConfig) (*Redriver, error) {
	cfg := *cfgRef

	api := cfg.API
	if api == nil {
		clientCfg := new(Config)

		clientCfg.AWSRegion = cfg.AWSRegion
		clientCfg.Endpoint = cfg.Endpoint
		clientCfg.AccessKeyID = cfg.AccessKeyID
		clientCfg.SecretAccessKey = cfg.SecretAccessKey

		client, err := NewAWSClient(ctx, clientCfg)
		if err != nil {
			return nil, err
		}

		api = client
	}

	return &Redriver{
		api:          api,
		maxPerSecond: cfg.MaxPerSecond,
		poll:         orDefault(cfg.PollInterval, DefaultRedrivePollInterval),
		timeout:      orDefault(cfg.Timeout, DefaultRedriveTimeout),
	}, nil
}

// Wait is the longest a Redrive built from c waits: its timeout plus one poll (each
// defaulted when unset). A decorator bounding Redrive must allow at least this.
func (c *RedriverConfig) Wait() time.Duration {
	return orDefault(c.Timeout, DefaultRedriveTimeout) +
		orDefault(c.PollInterval, DefaultRedrivePollInterval)
}

// orDefault is d, or fallback when d is not positive.
func orDefault(d, fallback time.Duration) time.Duration {
	if d > 0 {
		return d
	}

	return fallback
}

// queueState is what Redrive reads about one queue.
type queueState struct {
	// url is the queue's URL.
	url string

	// arn is the queue's ARN.
	arn string

	// depth is its visible plus in-flight messages.
	depth int64
}

// Redrive moves dlq's messages to source with an explicit destination: SQS returns a
// message to its origin without one only when SQS itself dead-lettered it. An empty DLQ
// starts nothing. A running task is followed, a cancelling one waited out first. A task
// still running when the wait ends is reported as RedriveRunning with a nil error; a
// failed task is CodeUpstream carrying SQS's reason; a missing queue is CodeNotFound.
func (r *Redriver) Redrive(
	ctx context.Context,
	dlq, source string,
) (interfaces.RedriveReport, error) {
	dlqQueue, err := r.queue(ctx, dlq)
	if err != nil {
		return interfaces.RedriveReport{}, err
	}

	target, err := r.queue(ctx, source)
	if err != nil {
		return interfaces.RedriveReport{}, err
	}

	if dlqQueue.depth == 0 {
		return interfaces.RedriveReport{
			State: interfaces.RedriveCompleted, Moved: 0, Remaining: 0,
		}, nil
	}

	deadline := time.Now().Add(r.timeout)

	task, err := r.follow(ctx, dlqQueue.arn, target.arn, deadline)
	if err != nil {
		return interfaces.RedriveReport{}, err
	}

	return r.report(ctx, dlqQueue, task)
}

// moveTask is one SQS message move task as ListMessageMoveTasks reports it.
type moveTask = sqstypes.ListMessageMoveTasksResultEntry

// follow returns the DLQ's move task once it is no longer running, or as it stands at
// deadline: it follows a running task, waits out a cancelling one, and otherwise starts
// one to destination. A nil task means SQS lists none.
func (r *Redriver) follow(
	ctx context.Context,
	sourceArn, destinationArn string,
	deadline time.Time,
) (*moveTask, error) {
	task, err := r.settled(ctx, sourceArn, deadline)
	if err != nil {
		return nil, err
	}

	if status(task) == taskCancelling {
		return task, nil
	}

	if status(task) != taskRunning {
		err = r.start(ctx, sourceArn, destinationArn)
		if err != nil {
			return nil, err
		}
	}

	return r.await(ctx, sourceArn, deadline)
}

// settled returns the DLQ's newest move task, first waiting out one that is
// cancelling (SQS refuses a new start until it is cancelled).
func (r *Redriver) settled(
	ctx context.Context,
	sourceArn string,
	deadline time.Time,
) (*moveTask, error) {
	task, err := r.latest(ctx, sourceArn)
	if err != nil || status(task) != taskCancelling {
		return task, err
	}

	return r.await(ctx, sourceArn, deadline)
}

// status is task's status, or "" when there is no task.
func status(task *moveTask) string {
	if task == nil {
		return ""
	}

	return aws.ToString(task.Status)
}

// await polls the DLQ's newest move task until it is neither running nor cancelling,
// or until deadline, and returns it as it then stands.
func (r *Redriver) await(
	ctx context.Context,
	sourceArn string,
	deadline time.Time,
) (*moveTask, error) {
	for {
		task, err := r.latest(ctx, sourceArn)
		if err != nil {
			return nil, err
		}

		if stopped(task, deadline) {
			return task, nil
		}

		select {
		case <-ctx.Done():
			return task, apperr.Wrap(ctx.Err(),
				apperr.ContextCode(ctx.Err(), apperr.CodeCanceled),
				"sqs redrive: waiting for the move task")
		case <-time.After(r.poll):
		}
	}
}

// stopped reports whether await is done with task: it is neither running nor
// cancelling (none counts as done), or deadline has passed.
func stopped(task *moveTask, deadline time.Time) bool {
	current := status(task)

	return current != taskRunning && current != taskCancelling ||
		!time.Now().Before(deadline)
}

// latest returns the DLQ's newest move task (SQS lists them newest first), or nil when
// there is none.
func (r *Redriver) latest(ctx context.Context, sourceArn string) (*moveTask, error) {
	out, err := r.api.ListMessageMoveTasks(ctx, &awssqs.ListMessageMoveTasksInput{
		SourceArn:  aws.String(sourceArn),
		MaxResults: aws.Int32(1),
	})
	if err != nil {
		return nil, classify(err, "sqs list message move tasks")
	}

	return newest(out.Results), nil
}

// newest is the first of tasks (SQS lists them newest first), or nil when empty.
func newest(tasks []moveTask) *moveTask {
	if len(tasks) == 0 {
		return nil
	}

	return &tasks[0]
}

// start starts a move task from sourceArn to destinationArn at the configured rate.
func (r *Redriver) start(ctx context.Context, sourceArn, destinationArn string) error {
	input := &awssqs.StartMessageMoveTaskInput{
		SourceArn:                    aws.String(sourceArn),
		DestinationArn:               aws.String(destinationArn),
		MaxNumberOfMessagesPerSecond: nil,
	}
	if r.maxPerSecond > 0 {
		input.MaxNumberOfMessagesPerSecond = aws.Int32(r.maxPerSecond)
	}

	_, err := r.api.StartMessageMoveTask(ctx, input)
	if err != nil {
		return classify(err, "sqs start message move task")
	}

	return nil
}

// report turns the task's last state into the report: a failed task is an error; a
// running one reports what it still has to move; a finished one (or none) re-reads the
// DLQ's depth, so a message that dead-lettered again since counts as remaining.
func (r *Redriver) report(
	ctx context.Context,
	dlq queueState,
	task *moveTask,
) (interfaces.RedriveReport, error) {
	moved := movedBy(task)

	switch status(task) {
	case taskFailed:
		return interfaces.RedriveReport{}, apperr.New(apperr.CodeUpstream,
			"sqs redrive failed: "+aws.ToString(task.FailureReason))
	case taskRunning, taskCancelling:
		remaining := dlq.depth - moved
		if task.ApproximateNumberOfMessagesToMove != nil {
			remaining = *task.ApproximateNumberOfMessagesToMove
		}

		return interfaces.RedriveReport{
			State: interfaces.RedriveRunning, Moved: moved, Remaining: remaining,
		}, nil
	}

	after, err := r.attributes(ctx, dlq.url)
	if err != nil {
		return interfaces.RedriveReport{}, err
	}

	state := interfaces.RedriveCompleted
	if status(task) == taskCancelled {
		state = interfaces.RedriveCanceled
	}

	return interfaces.RedriveReport{
		State: state, Moved: moved, Remaining: after.depth,
	}, nil
}

// movedBy is how many messages task moved; 0 when there is no task.
func movedBy(task *moveTask) int64 {
	if task == nil {
		return 0
	}

	return task.ApproximateNumberOfMessagesMoved
}

// queue resolves name's URL, ARN and depth; a missing queue is CodeNotFound.
func (r *Redriver) queue(ctx context.Context, name string) (queueState, error) {
	out, err := r.api.GetQueueUrl(ctx, &awssqs.GetQueueUrlInput{
		QueueName:              aws.String(name),
		QueueOwnerAWSAccountId: nil,
	})
	if err != nil {
		var missing *sqstypes.QueueDoesNotExist

		if apperr.As(err, &missing) {
			return queueState{}, apperr.Wrap(err, apperr.CodeNotFound,
				"sqs redrive: queue "+name+" does not exist")
		}

		return queueState{}, classify(err, "sqs get queue url")
	}

	return r.attributes(ctx, aws.ToString(out.QueueUrl))
}

// attributes reads url's ARN and its visible plus in-flight depth.
func (r *Redriver) attributes(ctx context.Context, url string) (queueState, error) {
	out, err := r.api.GetQueueAttributes(ctx, &awssqs.GetQueueAttributesInput{
		QueueUrl: aws.String(url),
		AttributeNames: []sqstypes.QueueAttributeName{
			sqstypes.QueueAttributeNameQueueArn,
			sqstypes.QueueAttributeNameApproximateNumberOfMessages,
			sqstypes.QueueAttributeNameApproximateNumberOfMessagesNotVisible,
		},
	})
	if err != nil {
		return queueState{}, classify(err, "sqs get queue attributes")
	}

	attrs := out.Attributes
	visible := count(
		attrs[string(sqstypes.QueueAttributeNameApproximateNumberOfMessages)],
	)
	inFlight := count(
		attrs[string(sqstypes.QueueAttributeNameApproximateNumberOfMessagesNotVisible)],
	)

	return queueState{
		url:   url,
		arn:   attrs[string(sqstypes.QueueAttributeNameQueueArn)],
		depth: visible + inFlight,
	}, nil
}

// decimal and bits64 are the base and width SQS count attributes parse with.
const (
	decimal = 10
	bits64  = 64
)

// count parses an SQS count attribute; an absent or malformed one is 0.
func count(raw string) int64 {
	n, err := strconv.ParseInt(raw, decimal, bits64)
	if err != nil {
		return 0
	}

	return n
}

// classify codes an SQS error: an access refusal is CodeForbidden, anything else an
// unavailable upstream (retried by the client tier).
func classify(err error, operation string) error {
	var apiErr smithy.APIError

	if apperr.As(err, &apiErr) {
		switch apiErr.ErrorCode() {
		case "AccessDenied", "AccessDeniedException", "KMS.AccessDeniedException":
			return apperr.Wrap(err, apperr.CodeForbidden, operation)
		}
	}

	return apperr.Wrap(err, apperr.CodeUnavailable, operation)
}
