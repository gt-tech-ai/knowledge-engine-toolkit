package unit_test

import (
	"testing"

	"github.com/stretchr/testify/require"
	"go.uber.org/zap"
	"go.uber.org/zap/zaptest/observer"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

// TestApperr_LogLevelByCode tests the level each code's refusal logs at and whether it
// carries a stack.
//
// Why this test is important:
//   - an expected client refusal logged at error with a stack drowns the real
//     failures; the taxonomy's log_level column is the one fact every edge reads.
//
// What it tests:
//   - NOT_FOUND, INVALID_INPUT, CONFLICT, CANCELED, RESOURCE_EXHAUSTED and
//     FAILED_PRECONDITION log at info; UNAUTHORIZED and FORBIDDEN at warn; INTERNAL,
//     UNKNOWN, TIMEOUT, UNAVAILABLE, INGESTION_ERROR, QUALITY_FAILED and UPSTREAM, and a
//     code the taxonomy does not declare, at error;
//   - only the error-level codes log a stack.
func TestApperr_LogLevelByCode(t *testing.T) {
	t.Parallel()

	cases := map[apperr.ErrorCode]apperr.Severity{
		apperr.CodeNotFound:            apperr.SeverityInfo,
		apperr.CodeInvalidInput:        apperr.SeverityInfo,
		apperr.CodeConflict:            apperr.SeverityInfo,
		apperr.CodeCanceled:            apperr.SeverityInfo,
		apperr.CodeResourceExhausted:   apperr.SeverityInfo,
		apperr.CodeFailedPrecondition:  apperr.SeverityInfo,
		apperr.CodeUnauthorized:        apperr.SeverityWarn,
		apperr.CodeForbidden:           apperr.SeverityWarn,
		apperr.CodeUnknown:             apperr.SeverityError,
		apperr.CodeInternal:            apperr.SeverityError,
		apperr.CodeTimeout:             apperr.SeverityError,
		apperr.CodeUnavailable:         apperr.SeverityError,
		apperr.CodeIngestion:           apperr.SeverityError,
		apperr.CodeQualityFailed:       apperr.SeverityError,
		apperr.CodeUpstream:            apperr.SeverityError,
		apperr.ErrorCode("UNDECLARED"): apperr.SeverityError,
	}

	for code, want := range cases {
		require.Equal(t, want, apperr.LogLevel(code), string(code))
		require.Equal(
			t,
			want == apperr.SeverityError,
			apperr.LogsStack(code),
			string(code),
		)
	}
}

// The log keys an AppError's origin stack is written under: the object path (ZapError),
// the flat path (ZapFields) and the slog handler.
const (
	objectStackKey = "stack"
	flatStackKey   = "error_stack"
	slogStackKey   = "stacktrace"
)

// zapPaths is the number of zap paths loggedAppError exercises.
const zapPaths = 2

// loggedAppError logs err through both zap paths into an observer and returns the
// merged context of the two entries.
func loggedAppError(t *testing.T, err *apperr.AppError) []map[string]any {
	t.Helper()

	core, observed := observer.New(zap.DebugLevel)
	logger := zap.New(core)

	logger.Error("object path", apperr.ZapError(err))
	logger.Error("flat path", apperr.ZapFields(err)...)

	entries := observed.All()
	require.Len(t, entries, zapPaths)

	return []map[string]any{entries[0].ContextMap(), entries[1].ContextMap()}
}

// TestAppErrorLog_OmitsStackForExpectedCodes tests that a client-fault code writes no
// origin stack on either zap path, while a failure keeps it.
//
// Why this test is important:
//   - a stack on every expected refusal (a missing record, a rejected field) is the
//     bulk of an error log and hides the failures that need one.
//
// What it tests:
//   - INVALID_INPUT, NOT_FOUND, CONFLICT, FAILED_PRECONDITION and RESOURCE_EXHAUSTED
//     write no stack, error_stack or stacktrace through ZapError or ZapFields;
//   - INTERNAL and UNKNOWN write one on both paths.
func TestAppErrorLog_OmitsStackForExpectedCodes(t *testing.T) {
	t.Parallel()

	quiet := []apperr.ErrorCode{
		apperr.CodeInvalidInput, apperr.CodeNotFound, apperr.CodeConflict,
		apperr.CodeFailedPrecondition, apperr.CodeResourceExhausted,
	}
	for _, code := range quiet {
		for _, ctx := range loggedAppError(t, apperr.New(code, "refused")) {
			keys := flatten(ctx)

			for _, key := range []string{objectStackKey, flatStackKey, slogStackKey} {
				require.NotContains(t, keys, key, string(code))
			}
		}
	}

	for _, code := range []apperr.ErrorCode{apperr.CodeInternal, apperr.CodeUnknown} {
		logged := loggedAppError(t, apperr.New(code, "failed"))
		require.Contains(t, flatten(logged[0]), objectStackKey, string(code))
		require.Contains(t, flatten(logged[1]), flatStackKey, string(code))
	}
}

// flatten returns the keys of ctx and of its nested "error" object, joined as a set.
func flatten(ctx map[string]any) map[string]bool {
	keys := map[string]bool{}

	for k, v := range ctx {
		keys[k] = true

		if nested, ok := v.(map[string]any); ok {
			for nk := range nested {
				keys[nk] = true
			}
		}
	}

	return keys
}
