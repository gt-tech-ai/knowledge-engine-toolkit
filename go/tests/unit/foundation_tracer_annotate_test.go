package unit_test

import (
	"context"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/otel/attribute"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/tracer"
)

// annotateCount is the integer attribute TestTracer_AnnotateStampsTheActiveSpan sets.
const annotateCount = 2

// recordingProvider returns an SDK tracer provider and the recorder its ended spans
// land in, shut down when the test ends.
func recordingProvider(t *testing.T) (*sdktrace.TracerProvider, *tracetest.SpanRecorder) {
	t.Helper()

	recorder := tracetest.NewSpanRecorder()
	provider := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder))

	t.Cleanup(func() { assert.NoError(t, provider.Shutdown(context.Background())) })

	return provider, recorder
}

// spanAttributes returns an ended span's attributes by key.
func spanAttributes(span sdktrace.ReadOnlySpan) map[attribute.Key]attribute.Value {
	out := map[attribute.Key]attribute.Value{}
	for _, kv := range span.Attributes() {
		out[kv.Key] = kv.Value
	}

	return out
}

// TestTracer_AnnotateStampsTheActiveSpan tests that Annotate sets attributes on the
// span active in the context.
//
// Why this test is important:
//   - A client stamps what only it knows (a model call's provider and usage) on the
//     span its tier started; an attribute that never reaches the span leaves every
//     dashboard that groups by it empty.
//
// What it tests:
//   - An attribute set inside a started SDK span is recorded on that span.
//   - A context with no span neither panics nor records anything.
func TestTracer_AnnotateStampsTheActiveSpan(t *testing.T) {
	t.Parallel()

	provider, recorder := recordingProvider(t)

	ctx, span := provider.Tracer("annotate").Start(context.Background(), "op")
	tracer.Annotate(ctx, attribute.String("k", "v"), attribute.Int("n", annotateCount))
	span.End()

	ended := recorder.Ended()
	require.Len(t, ended, 1)

	attrs := spanAttributes(ended[0])
	assert.Equal(t, "v", attrs["k"].AsString())
	assert.Equal(t, int64(annotateCount), attrs["n"].AsInt64())

	assert.NotPanics(t, func() {
		tracer.Annotate(context.Background(), attribute.String("k", "v"))
	})
	assert.Len(t, recorder.Ended(), 1)
}
