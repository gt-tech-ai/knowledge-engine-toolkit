package unit_test

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/trace"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/tracer"
)

// prevTraceparent is the previous turn's root span used across the conversation tests.
const prevTraceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"

// TestInjectConversation_SetsBaggageKeys tests that the edge's conversation is
// carried as the three W3C baggage members every downstream service reads.
//
// Why this test is important:
//   - The Python reader reads exactly conversation.id, turn.index and
//     turn.prev_traceparent; a renamed or mis-encoded member silently unthreads
//     every downstream span of the conversation
//
// What it tests:
//   - ParseTraceparent round-trips a valid traceparent and rejects garbage
//   - the baggage carries the id, the decimal turn index and the previous turn's
//     traceparent, byte-for-byte
//   - an id outside ^[A-Za-z0-9_-]{1,64}$ leaves the context's baggage untouched
func TestInjectConversation_SetsBaggageKeys(t *testing.T) {
	t.Parallel()

	prev, ok := tracer.ParseTraceparent(prevTraceparent)
	require.True(t, ok)

	_, bad := tracer.ParseTraceparent("not-a-traceparent")
	assert.False(t, bad)

	ctx := tracer.InjectConversation(
		context.Background(),
		&tracer.Conversation{ID: "conv_42", TurnIndex: 3, Prev: prev},
	)
	bag := baggage.FromContext(ctx)

	assert.Equal(t, "conv_42", bag.Member("conversation.id").Value())
	assert.Equal(t, "3", bag.Member("turn.index").Value())
	assert.Equal(t, prevTraceparent, bag.Member("turn.prev_traceparent").Value())

	untouched := tracer.InjectConversation(
		context.Background(),
		&tracer.Conversation{ID: textABCom, TurnIndex: 1, Prev: trace.SpanContext{}},
	)
	assert.Equal(t, 0, baggage.FromContext(untouched).Len())
}

// TestConversationStartOptions_LinksPrevTurn tests that a later turn's root span
// is stamped with the conversation attributes and linked to the previous turn.
//
// Why this test is important:
//   - Each turn is its own trace; the attributes group them and the link lets an
//     operator walk back to the previous turn
//
// What it tests:
//   - the options carry exactly conversation.id and turn.index attributes
//   - exactly one link, to the previous turn's span context
func TestConversationStartOptions_LinksPrevTurn(t *testing.T) {
	t.Parallel()

	prev, ok := tracer.ParseTraceparent(prevTraceparent)
	require.True(t, ok)

	cfg := trace.NewSpanStartConfig(
		tracer.ConversationStartOptions(
			&tracer.Conversation{ID: "c1", TurnIndex: 2, Prev: prev},
		)...)

	assert.Equal(t, []attribute.KeyValue{
		attribute.String("conversation.id", "c1"),
		attribute.Int("turn.index", 2),
	}, cfg.Attributes())
	require.Len(t, cfg.Links(), 1)
	assert.Equal(t, prev, cfg.Links()[0].SpanContext)
}

// TestConversationStartOptions_FirstTurnHasNoLink tests that the first turn
// carries the attributes but no link.
//
// Why this test is important:
//   - A link to an invalid (zero) span context renders as a dangling reference in
//     the trace backend
//
// What it tests:
//   - turn 0 with no previous span: the two attributes and zero links
func TestConversationStartOptions_FirstTurnHasNoLink(t *testing.T) {
	t.Parallel()

	cfg := trace.NewSpanStartConfig(
		tracer.ConversationStartOptions(
			&tracer.Conversation{ID: "c1", TurnIndex: 0, Prev: trace.SpanContext{}},
		)...)

	assert.Len(t, cfg.Attributes(), wantAttributesLen)
	assert.Empty(t, cfg.Links())
}

// TestConversationStartOptions_RejectsInvalidConversation tests that a malformed
// conversation stamps nothing on the root span.
//
// Why this test is important:
//   - The id often comes from an untrusted request header; InjectConversation
//     already refuses a malformed one for baggage, and the span path must refuse
//     it too, or a multi-KB or PII-shaped value lands as a span attribute
//
// What it tests:
//   - an id with an "@", a 65-character id and a negative turn index each yield
//     no options: zero attributes and zero links, even with a valid Prev
func TestConversationStartOptions_RejectsInvalidConversation(t *testing.T) {
	t.Parallel()

	prev, ok := tracer.ParseTraceparent(prevTraceparent)
	require.True(t, ok)

	for _, conversation := range []tracer.Conversation{
		{ID: "user@example.com", TurnIndex: 1, Prev: prev},
		{ID: strings.Repeat(textA, repeatInputConversation), TurnIndex: 1, Prev: prev},
		{ID: "c1", TurnIndex: -1, Prev: prev},
	} {
		opts := tracer.ConversationStartOptions(&conversation)
		assert.Empty(
			t,
			opts,
			"conversation %q turn %d",
			conversation.ID,
			conversation.TurnIndex,
		)
	}
}

const (
	// repeatInputConversation is the count passed to Repeat in
	// TestConversationStartOptions_RejectsInvalidConversation.
	repeatInputConversation = 65

	// wantAttributesLen is the expected attributes len.
	wantAttributesLen = 2
)

// conversationExpect is the conversation a vector's carrier reads as.
type conversationExpect struct {
	// Prev is the previous turn's traceparent; nil on the first turn.
	Prev *string `json:"prev"`

	// ConversationID is the conversation id.
	ConversationID string `json:"conversation_id"`

	// TurnIndex is the turn's 0-based index.
	TurnIndex int `json:"turn_index"`
}

// conversationVector is one row of testdata/tracer/conversation_vectors.json: a baggage
// carrier and the conversation the reader reads from it.
type conversationVector struct {
	// Members are the carrier's baggage members.
	Members map[string]string `json:"members"`

	// Expect is the conversation read from Members; nil reads no conversation.
	Expect *conversationExpect `json:"expect"`

	// Name labels the row.
	Name string `json:"name"`

	// Written marks a row whose Members are exactly what the writer sends for Expect.
	Written bool `json:"written"`
}

// TestConversation_WritesTheNewMembers tests that InjectConversation writes exactly the
// members the shared vectors say a writer sends.
//
// Why this test is important:
//   - The Go writer and the Python reader meet only on the wire; the vectors file is the
//     one contract both suites read, so a writer that drifts to other member names fails
//     here instead of silently unthreading conversations.
//
// What it tests:
//   - For every row marked written, injecting its expected conversation sets exactly
//     its members (conversation.id, turn.index and, with a previous turn,
//     turn.prev_traceparent) and no other member.
func TestConversation_WritesTheNewMembers(t *testing.T) {
	t.Parallel()

	raw, err := os.ReadFile(filepath.Join(
		textDotDot,
		textDotDot,
		textDotDot,
		"testdata",
		"tracer",
		"conversation_vectors.json",
	))
	require.NoError(t, err)

	var vectors []conversationVector

	require.NoError(t, json.Unmarshal(raw, &vectors))

	written := 0

	for _, vector := range vectors {
		if !vector.Written {
			continue
		}

		written++

		require.NotNil(t, vector.Expect, vector.Name)

		conversation := tracer.Conversation{
			ID:        vector.Expect.ConversationID,
			TurnIndex: vector.Expect.TurnIndex,
			Prev:      trace.SpanContext{},
		}
		if vector.Expect.Prev != nil {
			prev, ok := tracer.ParseTraceparent(*vector.Expect.Prev)
			require.True(t, ok, vector.Name)

			conversation.Prev = prev
		}

		bag := baggage.FromContext(
			tracer.InjectConversation(context.Background(), &conversation),
		)

		got := map[string]string{}
		for _, member := range bag.Members() {
			got[member.Key()] = member.Value()
		}

		assert.Equal(t, vector.Members, got, vector.Name)
	}

	assert.Positive(t, written)
}
