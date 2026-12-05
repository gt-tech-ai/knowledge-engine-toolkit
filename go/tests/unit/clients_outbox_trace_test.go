package unit_test

import (
	"context"
	"testing"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	awssqs "github.com/aws/aws-sdk-go-v2/service/sqs"
	sqstypes "github.com/aws/aws-sdk-go-v2/service/sqs/types"
	"github.com/aws/smithy-go/middleware"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	oteltrace "go.opentelemetry.io/otel/trace"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/messaging/sqs"
	outboxsqs "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/outbox/sqs"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

// sqsSinkAttributeLimit is SQS's limit on the message attributes of one message.
const sqsSinkAttributeLimit = 10

// tracedRecord is one record carrying a W3C trace context in its attributes, a key, and
// a CreatedAt in a non-UTC zone.
func tracedRecord(spanContext oteltrace.SpanContext) types.OutboxRecord {
	rec := sinkRecords(1)[0]

	rec.Key = textDoc7
	rec.CreatedAt = time.Date(
		dateInput, dateInputRecords, dateInputSinkRecords,
		sinkRecordsHour, sinkRecordsMinute, 0, tracedRecordNanos,
		time.FixedZone(textX, -3600),
	)
	rec.Attributes = map[string]string{
		types.OutboxTraceParentAttribute: "00-" + spanContext.TraceID().String() +
			"-" + spanContext.SpanID().String() + "-01",
		types.OutboxTraceStateAttribute: "vendor=value",
	}

	return rec
}

// sendOne sends recs through an SQS sink over a mock API and returns the attributes
// of each entry it sent.
func sendOne(
	t *testing.T,
	recs []types.OutboxRecord,
) []map[string]sqstypes.MessageAttributeValue {
	t.Helper()

	api := mocks.NewMockOutboxSQSAPI(gomock.NewController(t))
	api.EXPECT().GetQueueUrl(gomock.Any(), gomock.Any()).
		Return(&awssqs.GetQueueUrlOutput{
			QueueUrl:       aws.String(textU),
			ResultMetadata: middleware.Metadata{},
		}, nil)

	var sent []map[string]sqstypes.MessageAttributeValue

	api.EXPECT().SendMessageBatch(gomock.Any(), gomock.Any()).DoAndReturn(func(
		_ context.Context, in *awssqs.SendMessageBatchInput, _ ...func(*awssqs.Options),
	) (*awssqs.SendMessageBatchOutput, error) {
		out := new(awssqs.SendMessageBatchOutput)

		for _, entry := range in.Entries {
			sent = append(sent, entry.MessageAttributes)
			out.Successful = append(out.Successful,
				fixtures.Build(func(row *sqstypes.SendMessageBatchResultEntry) {
					row.Id = entry.Id
				}))
		}

		return out, nil
	})

	sink, err := outboxsqs.New(
		outboxsqs.Config{Queue: textQ, Routes: nil, FairQueues: nil},
		api,
	)
	require.NoError(t, err)
	require.Equal(t, make([]error, len(recs)), sink.Send(t.Context(), recs))

	return sent
}

// TestSQSSink_CarriesTraceContextAndEnqueueTime tests the trace and enqueue-time
// attributes of an outbox message.
//
// Why this test is important:
//   - The outbox decouples the request that wrote a record from the relay that sends
//     it, so the request's trace survives the hop only if the record's traceparent
//     rides on the message; without it every consumer starts a disconnected trace.
//   - A consumer measures end-to-end lag from when the row was written, not from when
//     the relay sent it (SQS's SentTimestamp), so the row's CreatedAt must be on the
//     message in one fixed, parseable format.
//
// What it tests:
//   - A record with traceparent and tracestate attributes and a CreatedAt is sent with
//     both as String attributes and enqueued_at = CreatedAt in UTC, RFC 3339 nano,
//     beside outbox_id, tenant, lane and partition_key, within SQS's 10-attribute limit.
//   - A record with no trace attributes and a zero CreatedAt carries none of the three.
func TestSQSSink_CarriesTraceContextAndEnqueueTime(t *testing.T) {
	t.Parallel()

	traced := tracedRecord(sampledSpanContext())
	plain := sinkRecords(1)[0]

	plain.CreatedAt = time.Time{}

	sent := sendOne(t, []types.OutboxRecord{traced, plain})
	require.Len(t, sent, tracedSends)

	got := map[string]string{}

	for name, value := range sent[0] {
		assert.Equal(t, "String", aws.ToString(value.DataType), name)

		got[name] = aws.ToString(value.StringValue)
	}

	assert.Equal(t, map[string]string{
		textOutboxID:                     traced.ID.String(),
		textTenant:                       textOrg1,
		textLane:                         textAudit,
		interfaces.PartitionKeyAttribute: textDoc7,
		types.OutboxTraceParentAttribute: traced.Attributes[types.OutboxTraceParentAttribute],
		types.OutboxTraceStateAttribute:  "vendor=value",
		interfaces.EnqueuedAtAttribute:   "2026-10-10T00:30:00.000000123Z",
	}, got)
	assert.LessOrEqual(t, len(sent[0]), sqsSinkAttributeLimit)
	assert.NotContains(t, sent[1], types.OutboxTraceParentAttribute)
	assert.NotContains(t, sent[1], types.OutboxTraceStateAttribute)
	assert.NotContains(t, sent[1], interfaces.EnqueuedAtAttribute)
}

// TestSQSSink_ConsumerContinuesTheRecordsTrace tests that a message the outbox sink sent
// is handled on the trace of the request that wrote its record.
//
// Why this test is important:
//   - The point of carrying the traceparent is that the SQS subscriber continues it;
//     an attribute name the subscriber's propagator does not read would leave the
//     consumer on a new trace with nothing failing.
//
// What it tests:
//   - Feeding the sink's attributes to the SQS subscriber runs the handler on a context
//     whose trace id is the record's, and its Metadata carries enqueued_at as sent.
func TestSQSSink_ConsumerContinuesTheRecordsTrace(t *testing.T) {
	t.Parallel()

	otel.SetTextMapPropagator(propagation.TraceContext{})

	spanContext := sampledSpanContext()
	sent := sendOne(t, []types.OutboxRecord{tracedRecord(spanContext)})
	require.Len(t, sent, 1)

	api := mocks.NewMockAPI(gomock.NewController(t))
	api.EXPECT().GetQueueUrl(gomock.Any(), gomock.Any()).
		Return(&awssqs.GetQueueUrlOutput{
			QueueUrl:       aws.String(textU),
			ResultMetadata: middleware.Metadata{},
		}, nil).AnyTimes()
	api.EXPECT().ReceiveMessage(gomock.Any(), gomock.Any()).
		DoAndReturn(scriptedReceive([]receiveResult{{
			err: nil,
			batch: []sqstypes.Message{fixtures.Build(func(row *sqstypes.Message) {
				row.MessageId = aws.String(textM1)
				row.Body = aws.String(textX)
				row.ReceiptHandle = aws.String(textRh1)
				row.MessageAttributes = sent[0]
			})},
		}})).AnyTimes()
	api.EXPECT().DeleteMessageBatch(gomock.Any(), gomock.Any()).
		Return(new(awssqs.DeleteMessageBatchOutput), nil).AnyTimes()

	sub, err := sqs.NewSubscriber(t.Context(), fixtures.BuildRef(func(row *sqs.Config) {
		row.API = api
		row.BaseBackoff = time.Millisecond
	}))
	require.NoError(t, err)

	type delivery struct {
		metadata map[string]string
		trace    oteltrace.TraceID
	}

	got := make(chan delivery, 1)

	require.NoError(t, sub.Subscribe(context.Background(), textQ,
		func(ctx context.Context, m *interfaces.Message) error {
			got <- delivery{trace: traceOf(ctx), metadata: m.Metadata}

			return nil
		}))

	handled := recv(t, got, "the handler to run")
	require.NoError(t, sub.Close())
	assert.Equal(t, spanContext.TraceID(), handled.trace)
	assert.Equal(t,
		aws.ToString(sent[0][interfaces.EnqueuedAtAttribute].StringValue),
		handled.metadata[interfaces.EnqueuedAtAttribute])
}

const (
	// tracedRecordNanos is the nanosecond of tracedRecord's CreatedAt.
	tracedRecordNanos = 123

	// tracedSends is the number of records TestSQSSink_CarriesTraceContextAndEnqueueTime
	// sends.
	tracedSends = 2
)

const (
	// textSinkEnqueuedAt is sinkRecords' CreatedAt as its enqueued_at attribute.
	textSinkEnqueuedAt = "2026-10-10T00:30:00Z"

	// textOutboxID is the literal "outbox_id".
	textOutboxID = "outbox_id"
)
