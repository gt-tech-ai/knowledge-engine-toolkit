//go:build integration

package integration_test

import (
	"context"
	"strconv"
	"testing"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	awssqs "github.com/aws/aws-sdk-go-v2/service/sqs"
	sqstypes "github.com/aws/aws-sdk-go-v2/service/sqs/types"
	"github.com/stretchr/testify/suite"

	messagingclient "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/messaging"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/messaging/sqs"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/config/schema/infra"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	elasticmqdb "github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures/dbtest/elasticmq"
	testsuite "github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures/suite"
)

const (
	// redriveSourceQueue and redriveDLQ are the pair the redrive suite moves between.
	redriveSourceQueue = "redrive-facts"
	redriveDLQ         = "redrive-facts-dlq"
	// redriveMaxReceives is the source's receive count before SQS dead-letters.
	redriveMaxReceives = "1"
	// redriveMoved is how many messages the suite puts in the DLQ and moves back.
	redriveMoved = 3
)

// SQSRedriveSuite runs the SQS dead-letter redriver against a real ElasticMQ.
type SQSRedriveSuite struct {
	testsuite.ElasticMQIntegrationSuite

	raw       *awssqs.Client
	sourceURL string
	dlqURL    string
}

// TestSQSRedriveSuite is the testify entrypoint for the redrive suite.
//
// Why this test is important:
//   - The unit tests drive the redriver through a mock of SQS's move-task API; only a
//     real broker proves the calls, the explicit destination and the reported counts
//     behave as the mock assumes.
//
// What it tests:
//   - Wires SQSRedriveSuite into the runner.
func TestSQSRedriveSuite(t *testing.T) {
	t.Parallel()

	suite.Run(t, new(SQSRedriveSuite))
}

func (s *SQSRedriveSuite) SetupSuite() {
	s.ElasticMQIntegrationSuite.SetupSuite()

	ctx := context.Background()

	raw, err := sqs.NewAWSClient(ctx, fixtures.BuildRef(func(row *sqs.Config) {
		row.AWSRegion = textUsEast1
		row.Endpoint = s.ElasticMQEndpoint
		row.AccessKeyID = elasticmqdb.AccessKey
		row.SecretAccessKey = elasticmqdb.SecretKey
	}))
	s.Require().NoError(err)

	s.raw = raw
	s.dlqURL = s.createQueue(ctx, redriveDLQ, nil)

	dlqArn, err := s.raw.GetQueueAttributes(ctx, &awssqs.GetQueueAttributesInput{
		QueueUrl: aws.String(s.dlqURL),
		AttributeNames: []sqstypes.QueueAttributeName{
			sqstypes.QueueAttributeNameQueueArn,
		},
	})
	s.Require().NoError(err)

	policy := `{"deadLetterTargetArn":"` +
		dlqArn.Attributes[string(sqstypes.QueueAttributeNameQueueArn)] +
		`","maxReceiveCount":"` + redriveMaxReceives + `"}`

	s.sourceURL = s.createQueue(ctx, redriveSourceQueue, map[string]string{
		string(sqstypes.QueueAttributeNameRedrivePolicy):     policy,
		string(sqstypes.QueueAttributeNameVisibilityTimeout): "1",
	})
}

// TestRedrive_MovesSentAndDeadLetteredMessagesBack verifies a redrive end to end.
//
// Why this test is important:
//   - A DLQ holds both messages SQS dead-lettered and messages an operator or a worker
//     sent there directly; SQS returns only the first kind to their origin on its own,
//     so the redriver names the destination. Both kinds must come back, and a second
//     redrive of the emptied DLQ must report zero and start nothing.
//
// What it tests:
//   - two messages sent to the DLQ and one dead-lettered by exceeding the source's
//     receive count are moved back: Moved 3, Remaining 0, completed, and 3 messages
//     are on the source; a second Redrive reports 0, 0, completed.
func (s *SQSRedriveSuite) TestRedrive_MovesSentAndDeadLetteredMessagesBack() {
	ctx := context.Background()

	s.send(ctx, s.dlqURL, "direct-1")
	s.send(ctx, s.dlqURL, "direct-2")
	s.deadLetter(ctx, "poisoned")

	redriver, err := messagingclient.NewRedriverFromConfig(ctx,
		fixtures.BuildRef(func(row *messagingclient.Config) {
			row.Kind = messagingclient.KindSQS
			row.SQS = infra.DefaultSQSConfig()
			row.SQS.Endpoint = s.ElasticMQEndpoint
			row.SQS.AccessKeyID = elasticmqdb.AccessKey
			row.SQS.SecretAccessKey = elasticmqdb.SecretKey
			row.Redrive.PollInterval = 100 * time.Millisecond
			row.Redrive.Timeout = 30 * time.Second
		}),
		new(messagingclient.RedriverDeps),
	)
	s.Require().NoError(err)

	report, err := redriver.Redrive(ctx, redriveDLQ, redriveSourceQueue)
	s.Require().NoError(err)
	s.Equal(interfaces.RedriveReport{
		State: interfaces.RedriveCompleted, Moved: redriveMoved, Remaining: 0,
	}, report)
	s.Equal(redriveMoved, s.depth(ctx, s.sourceURL),
		"the moved messages are on the source")

	again, err := redriver.Redrive(ctx, redriveDLQ, redriveSourceQueue)
	s.Require().NoError(err)
	s.Equal(interfaces.RedriveReport{
		State: interfaces.RedriveCompleted, Moved: 0, Remaining: 0,
	}, again)
}

// createQueue creates name with attrs and returns its URL.
func (s *SQSRedriveSuite) createQueue(
	ctx context.Context,
	name string,
	attrs map[string]string,
) string {
	s.T().Helper()

	out, err := s.raw.CreateQueue(ctx, &awssqs.CreateQueueInput{
		QueueName:  aws.String(name),
		Attributes: attrs,
		Tags:       nil,
	})
	s.Require().NoError(err, "create queue "+name)

	return aws.ToString(out.QueueUrl)
}

// send puts body on the queue at url.
func (s *SQSRedriveSuite) send(ctx context.Context, url, body string) {
	s.T().Helper()

	input := fixtures.BuildRef(func(row *awssqs.SendMessageInput) {
		row.QueueUrl = aws.String(url)
		row.MessageBody = aws.String(body)
	})

	_, err := s.raw.SendMessage(ctx, input)
	s.Require().NoError(err)
}

// deadLetter sends body to the source and receives it without deleting it until SQS
// moves it to the DLQ (one receive past maxReceiveCount), so the DLQ holds one more
// message than before.
func (s *SQSRedriveSuite) deadLetter(ctx context.Context, body string) {
	s.T().Helper()

	want := s.depth(ctx, s.dlqURL) + 1
	s.send(ctx, s.sourceURL, body)

	s.Require().Eventually(func() bool {
		_, err := s.raw.ReceiveMessage(ctx, fixtures.BuildRef(
			func(row *awssqs.ReceiveMessageInput) {
				row.QueueUrl = aws.String(s.sourceURL)
				row.MaxNumberOfMessages = 1
				row.WaitTimeSeconds = 1
			}))
		s.Require().NoError(err)

		return s.depth(ctx, s.dlqURL) == want
	}, 20*time.Second, 200*time.Millisecond, "the message never dead-lettered")
}

// depth is the queue's visible plus in-flight messages.
func (s *SQSRedriveSuite) depth(ctx context.Context, url string) int {
	s.T().Helper()

	out, err := s.raw.GetQueueAttributes(ctx, &awssqs.GetQueueAttributesInput{
		QueueUrl: aws.String(url),
		AttributeNames: []sqstypes.QueueAttributeName{
			sqstypes.QueueAttributeNameApproximateNumberOfMessages,
			sqstypes.QueueAttributeNameApproximateNumberOfMessagesNotVisible,
		},
	})
	s.Require().NoError(err)

	total := 0

	for _, key := range []sqstypes.QueueAttributeName{
		sqstypes.QueueAttributeNameApproximateNumberOfMessages,
		sqstypes.QueueAttributeNameApproximateNumberOfMessagesNotVisible,
	} {
		messages, err := strconv.Atoi(out.Attributes[string(key)])
		s.Require().NoError(err)

		total += messages
	}

	return total
}
