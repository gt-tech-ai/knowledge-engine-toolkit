package tracer

import (
	"context"
	"regexp"
	"strconv"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
)

// Conversation threading: one trace per turn, grouped by an opaque conversation
// id and linked to the previous turn's root span. The edge that owns the
// conversation calls InjectConversation so every downstream service receives the
// W3C baggage members below, and starts the turn's root span with
// ConversationStartOptions. The first two members are named as the span attributes
// they become, so a baggage-to-attribute copier yields exactly those attributes. The
// Python reader (techai_webutils.foundation.tracer.conversation) also accepts the
// previous member set for one release, when conversation.id is absent; this writer
// sends only these. testdata/tracer/conversation_vectors.json pins both.
const (
	// BaggageConversationID is the baggage member carrying the conversation id.
	BaggageConversationID = "conversation.id"
	// BaggageTurnIndex is the baggage member carrying the 0-based turn index.
	BaggageTurnIndex = "turn.index"
	// BaggagePrevTraceparent is the baggage member carrying the previous turn's
	// root span as a W3C traceparent.
	BaggagePrevTraceparent = "turn.prev_traceparent"
	// AttrConversationID is the span attribute stamped with the conversation id.
	AttrConversationID = "conversation.id"
	// AttrTurnIndex is the span attribute stamped with the turn index.
	AttrTurnIndex = "turn.index"
)

// conversationIDPattern bounds a conversation id: opaque, at most 64 characters,
// no PII-shaped characters (an e-mail or free text never reaches a span).
var conversationIDPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}$`)

// Conversation identifies the conversation turn a request belongs to.
type Conversation struct {
	// ID is the opaque conversation id (^[A-Za-z0-9_-]{1,64}$).
	ID string
	// Prev is the previous turn's root span; the zero value on the first turn.
	Prev trace.SpanContext
	// TurnIndex is the turn's 0-based position in the conversation.
	TurnIndex int
}

// ParseTraceparent returns the span context a W3C traceparent encodes, and
// false when the value is malformed.
func ParseTraceparent(s string) (trace.SpanContext, bool) {
	ctx := propagation.TraceContext{}.Extract(
		context.Background(),
		propagation.MapCarrier{"traceparent": s},
	)
	sc := trace.SpanContextFromContext(ctx)

	return sc, sc.IsValid()
}

// InjectConversation returns ctx with the conversation's baggage members set
// (the previous turn's traceparent only when Prev is valid). A conversation whose
// ID fails the id pattern, or a negative TurnIndex, leaves ctx unchanged, so a
// malformed id never propagates.
// c must not be nil.
func InjectConversation(ctx context.Context, conversation *Conversation) context.Context {
	if !conversationIDPattern.MatchString(conversation.ID) || conversation.TurnIndex < 0 {
		return ctx
	}

	values := map[string]string{
		BaggageConversationID: conversation.ID,
		BaggageTurnIndex:      strconv.Itoa(conversation.TurnIndex),
	}
	if conversation.Prev.IsValid() {
		carrier := propagation.MapCarrier{}
		propagation.TraceContext{}.Inject(
			trace.ContextWithRemoteSpanContext(context.Background(), conversation.Prev),
			carrier,
		)

		values[BaggagePrevTraceparent] = carrier.Get("traceparent")
	}

	bag, ok := withMembers(baggage.FromContext(ctx), values)
	if !ok {
		return ctx
	}

	return baggage.ContextWithBaggage(ctx, bag)
}

// withMembers adds the values to bag; false means one was rejected.
func withMembers(bag baggage.Baggage, values map[string]string) (baggage.Baggage, bool) {
	for key, value := range values {
		member, err := baggage.NewMemberRaw(key, value)
		if err != nil {
			return bag, false
		}

		bag, err = bag.SetMember(member)
		if err != nil {
			return bag, false
		}
	}

	return bag, true
}

// ConversationStartOptions returns the span start options for a turn's root
// span: the conversation.id and turn.index attributes, plus one link to the
// previous turn's root span when Prev is valid. A conversation InjectConversation
// would refuse (an ID failing the id pattern, or a negative TurnIndex) yields no
// options, so a malformed id never lands on a span.
// c must not be nil.
func ConversationStartOptions(conversation *Conversation) []trace.SpanStartOption {
	if !conversationIDPattern.MatchString(conversation.ID) || conversation.TurnIndex < 0 {
		return nil
	}

	opts := []trace.SpanStartOption{trace.WithAttributes(
		attribute.String(AttrConversationID, conversation.ID),
		attribute.Int(AttrTurnIndex, conversation.TurnIndex),
	)}
	if conversation.Prev.IsValid() {
		opts = append(
			opts,
			trace.WithLinks(trace.Link{SpanContext: conversation.Prev, Attributes: nil}),
		)
	}

	return opts
}
