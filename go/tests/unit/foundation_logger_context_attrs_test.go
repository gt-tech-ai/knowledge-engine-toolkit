package unit_test

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"strconv"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/logger"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/logger/logctx"
	stdliblogger "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/logger/stdlib"
	zaplogger "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/logger/zap"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
)

// TestLoggerWithAttrs_ScopesAttributesToTheContext tests context-scoped log
// attributes.
//
// Why this test is important:
//   - A consumer binds a unit of work's ids once (the entity a handler works on) so
//     every line logged under that context can be found by them; a binding that leaked
//     into the parent context would tag unrelated lines, and an unbounded set would let
//     a loop grow every line without limit.
//
// What it tests:
//   - WithAttrs adds key/value pairs to a child context and leaves the parent unchanged.
//   - Rebinding a key replaces its value in place; the first-bound order is kept.
//   - A context holds at most logger.MaxContextAttrs keys: new keys past it are dropped,
//     while an existing key can still be rebound.
func TestLoggerWithAttrs_ScopesAttributesToTheContext(t *testing.T) {
	t.Parallel()

	parent := logger.WithAttrs(t.Context(), textWorkID, "w-1")
	child := logger.WithAttrs(parent, "step", "parse", textWorkID, "w-2")

	assert.Equal(t, []slog.Attr{slog.String(textWorkID, "w-1")}, logger.Attrs(parent))
	assert.Equal(t, []slog.Attr{
		slog.String(textWorkID, "w-2"),
		slog.String("step", "parse"),
	}, logger.Attrs(child))
	assert.Nil(t, logger.Attrs(t.Context()))

	args := make([]any, 0, 2*(logger.MaxContextAttrs+1))
	for i := range logger.MaxContextAttrs + 1 {
		args = append(args, "k"+strconv.Itoa(i), i)
	}

	full := logger.WithAttrs(logger.WithAttrs(t.Context(), args...), "k0", "rebound")

	attrs := logger.Attrs(full)
	require.Len(t, attrs, logger.MaxContextAttrs)
	assert.Equal(t, slog.String("k0", "rebound"), attrs[0])
}

// TestStacktraceHandler_AppendsContextAttrs tests that the shared handler adds a
// context's attributes to every record logged with it.
//
// Why this test is important:
//   - Code logging through a raw *slog.Logger (logger.NewSlog) passes its context to
//     InfoContext and friends; unless the handler reads the bound attributes from it,
//     those lines lose the ids the rest of the unit of work carries.
//
// What it tests:
//   - A record logged with a context carrying WithAttrs pairs carries them as fields.
//   - A record logged with a bare context carries none.
func TestStacktraceHandler_AppendsContextAttrs(t *testing.T) {
	t.Parallel()

	var buf bytes.Buffer

	log := slog.New(logctx.NewStacktraceHandler(
		slog.NewJSONHandler(&buf, nil), slog.LevelError))
	ctx := logctx.WithAttrs(t.Context(), textWorkID, "w-9")

	log.InfoContext(ctx, "bound")

	line := map[string]any{}
	require.NoError(t, json.Unmarshal(buf.Bytes(), &line))
	assert.Equal(t, "w-9", line[textWorkID])

	buf.Reset()
	log.InfoContext(context.Background(), "unbound")

	line = map[string]any{}
	require.NoError(t, json.Unmarshal(buf.Bytes(), &line))
	assert.NotContains(t, line, textWorkID)
}

// TestLoggerWithContext_CarriesContextAttrs tests that both logger kinds bind a
// context's attributes in WithContext, like its correlation and trace ids.
//
// Why this test is important:
//   - The decorators log through Logger.WithContext(ctx); if it ignored the bound
//     attributes, a unit of work's lines from the client, repository and pipeline tiers
//     would not carry its ids.
//
// What it tests:
//   - A zap and a stdlib logger's WithContext over a context with no correlation or
//     trace id but a WithAttrs pair logs that pair.
func TestLoggerWithContext_CarriesContextAttrs(t *testing.T) {
	t.Parallel()

	if !fixtures.InReexec() {
		fixtures.ReexecTest(t, "TestLoggerWithContext_CarriesContextAttrs")

		return
	}

	ctx := logger.WithAttrs(context.Background(), textWorkID, textW3)

	zapOut := zapCaptureStdout(t, func() {
		zaplogger.New(&zaplogger.Config{
			Schema: "", Service: "", Env: "",
			Level: textInfo, Format: textStructuredFormat,
			RedactPII: false,
		}).WithContext(ctx).Info("zap")
	})
	assert.Equal(t, textW3, zapLastJSONLine(t, zapOut)[textWorkID])

	stdlibOut := zapCaptureStdout(t, func() {
		stdliblogger.New(&stdliblogger.Config{
			Schema: "", Service: "", Env: "",
			Level: textInfo, AddSource: false,
		}).WithContext(ctx).Info("stdlib")
	})
	assert.Equal(t, textW3, zapLastJSONLine(t, stdlibOut)[textWorkID])
}

const (
	// textWorkID is the literal "work_id".
	textWorkID = "work_id"

	// textW3 is the literal "w-3".
	textW3 = "w-3"
)
