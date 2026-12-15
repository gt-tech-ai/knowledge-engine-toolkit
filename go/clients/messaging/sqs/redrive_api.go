package sqs

import (
	"context"

	awssqs "github.com/aws/aws-sdk-go-v2/service/sqs"
)

// RedriveAPI is the subset of the AWS SQS client the Redriver uses: resolving the two
// queues and running a message move task between them. It is kept apart from API so a
// caller that mocks the publisher's and subscriber's seam is not asked for move-task
// calls it never makes. *awssqs.Client satisfies it; RedriverConfig.API injects a
// generated mock in black-box tests.
//
// SDK seam — mocks the AWS SQS SDK client (aws-sdk-go-v2/service/sqs), cannot compose
// with a core port.
type RedriveAPI interface {
	// GetQueueUrl resolves an existing queue's URL by name.
	GetQueueUrl(
		ctx context.Context,
		in *awssqs.GetQueueUrlInput,
		optFns ...func(*awssqs.Options),
	) (*awssqs.GetQueueUrlOutput, error)

	// GetQueueAttributes reads a queue's ARN and approximate depths.
	GetQueueAttributes(
		ctx context.Context,
		in *awssqs.GetQueueAttributesInput,
		optFns ...func(*awssqs.Options),
	) (*awssqs.GetQueueAttributesOutput, error)

	// StartMessageMoveTask starts moving a dead-letter queue's messages to a queue.
	StartMessageMoveTask(
		ctx context.Context,
		in *awssqs.StartMessageMoveTaskInput,
		optFns ...func(*awssqs.Options),
	) (*awssqs.StartMessageMoveTaskOutput, error)

	// ListMessageMoveTasks lists a source queue's most recent move tasks, newest first.
	ListMessageMoveTasks(
		ctx context.Context,
		in *awssqs.ListMessageMoveTasksInput,
		optFns ...func(*awssqs.Options),
	) (*awssqs.ListMessageMoveTasksOutput, error)
}

// Compile-time check: the SDK client is a RedriveAPI.
var _ RedriveAPI = (*awssqs.Client)(nil)
