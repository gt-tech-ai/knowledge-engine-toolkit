package tracer

import (
	"context"

	"go.opentelemetry.io/otel/attribute"
	oteltrace "go.opentelemetry.io/otel/trace"
)

// Annotate sets attrs on the span active in ctx. It opens no span: a client that knows
// what a span should carry (a model call's provider and token usage) stamps the span
// its caller or the client tier already started. It reaches spans of the OpenTelemetry
// backend; with no active span, or a span of the noop backend, it does nothing.
func Annotate(ctx context.Context, attrs ...attribute.KeyValue) {
	oteltrace.SpanFromContext(ctx).SetAttributes(attrs...)
}
