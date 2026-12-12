package unit_test

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	codec "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/jsonapi"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/transport/jsonapi"
)

// TestMiddleware_LargeBodyPassthrough tests that a response body over the 1 MiB
// safety limit is passed through untransformed.
//
// Why this test is important:
//   - Buffering and re-marshalling an arbitrarily large body would let a big
//     upstream response blow up memory in the gateway; the guard bounds that cost by
//     streaming oversized bodies straight through.
//
// What it tests:
//   - A matched LIST route whose inner body exceeds maxBodySize is returned
//     verbatim with the inner status, not wrapped in a JSON:API envelope.
func TestMiddleware_LargeBodyPassthrough(t *testing.T) {
	t.Parallel()

	big := make([]byte, (1<<20)+64) // just over the 1 MiB limit
	for i := range big {
		big[i] = 'a'
	}

	inner := http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set(textContentType, textMediaApplication)
		w.WriteHeader(http.StatusOK)

		_, _ = w.Write(big)
	})
	handler := jsonapi.Middleware(inner, docRoutes())

	rec := httptest.NewRecorder()
	req := httptest.NewRequestWithContext(
		t.Context(),
		http.MethodGet,
		textAPIV1Documents,
		http.NoBody,
	)
	req.Header.Set("Accept", textMediaApplication)
	handler.ServeHTTP(rec, req)

	res := rec.Result()
	body, err := io.ReadAll(res.Body)
	require.NoError(t, err)
	assert.Equal(t, http.StatusOK, res.StatusCode)
	assert.Len(t, body, len(big), "oversized body is streamed through unchanged")
}

// TestMiddleware_ReclassifiesVanguardBindingError tests that a Vanguard request-binding
// 500 (numeric google.rpc.Code UNKNOWN = 2) is corrected to a 400, while a genuine
// handler 500 (Internal = 13) is left alone.
//
// Why this test is important:
//   - Vanguard classifies a malformed REST request it can't BIND (an unknown query/path
//     field, an unparseable value) as code Unknown → HTTP 500, and writes the code as a
//     NUMBER (2), not the string "unknown". A request the server couldn't bind is the
//     CLIENT's fault, so it must be 400 — a 5xx there pollutes error rates + misleads
//     callers. Real application 500s (apperr → Internal = 13) must stay 500 so genuine
//     failures aren't masked. Asserting the numeric shape guards the exact body format
//     the live Vanguard transcoder emits (a string "unknown" would silently never match).
//
// What it tests:
//   - inner 500 + {"code":2} → the middleware responds 400 with code invalid_argument and
//     the fixed detail, none of Vanguard's decode text.
//   - inner 500 + {"code":13} → the middleware responds 500 (unchanged).
func TestMiddleware_ReclassifiesVanguardBindingError(t *testing.T) {
	t.Parallel()

	cases := []struct {
		name string
		code int
		want int
	}{
		{"vanguard binding error (code 2) is a 400", casesError, http.StatusBadRequest},
		{
			"real handler 500 (code 13) stays 500",
			casesBindingError,
			http.StatusInternalServerError,
		},
	}
	for _, testCase := range cases {
		t.Run(testCase.name, func(t *testing.T) {
			t.Parallel()

			inner := http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				w.WriteHeader(http.StatusInternalServerError)

				_, _ = w.Write(
					fmt.Appendf(
						nil,
						`{"code":%d,"message":"proto: decode error at byte 3"}`,
						testCase.code,
					),
				)
			})
			handler := jsonapi.Middleware(inner, docRoutes())

			rec := httptest.NewRecorder()
			req := httptest.NewRequestWithContext(
				t.Context(),
				http.MethodGet,
				textAPIV1Documents,
				http.NoBody,
			)
			handler.ServeHTTP(rec, req)

			assert.Equal(t, testCase.want, rec.Result().StatusCode)

			if testCase.want == http.StatusBadRequest {
				errObj := firstErrorObject(t, rec.Body.Bytes())
				assert.Equal(t, "invalid_argument", errObj["code"])
				assert.Equal(t, "the request could not be read", errObj["detail"])
				assert.NotContains(t, rec.Body.String(), "proto:")
				assert.NotContains(t, rec.Body.String(), "decode")
			}
		})
	}
}

// TestMiddleware_BindingFailureIsLoggedAndCounted tests that a request-binding failure
// logs the original message through the injected logger and counts a failure, with or
// without a logger.
//
// Why this test is important:
//   - The message Vanguard writes for a binding failure carries parser internals the
//     caller must not see, so the edge answers fixed text; the original has to reach an
//     operator through the logger, and an edge wired without one still has to show that
//     requests are being refused, or a spike in malformed requests is invisible.
//
// What it tests:
//   - with WithLogger, the logger receives one line at the level the taxonomy gives
//     INVALID_INPUT, carrying the method, the path template and an AppError holding the
//     original message;
//   - with only WithMetrics, nothing is logged;
//   - in both cases jsonapi_binding_failures_total counts exactly one failure.
func TestMiddleware_BindingFailureIsLoggedAndCounted(t *testing.T) {
	t.Parallel()

	for _, withLogger := range []bool{true, false} {
		ctrl := gomock.NewController(t)
		failures := mocks.NewMockCounter(ctrl)
		failures.EXPECT().Inc().Times(1)

		metrics := mocks.NewMockMetrics(ctrl)
		metrics.EXPECT().
			Counter("jsonapi_binding_failures_total", gomock.Any()).
			Return(failures)

		opts := []jsonapi.Option{jsonapi.WithMetrics(metrics)}

		if withLogger {
			logger := mocks.NewMockLogger(ctrl)
			logger.EXPECT().WithContext(gomock.Any()).Return(logger)
			logger.EXPECT().Info(
				"request could not be read",
				"method", http.MethodGet,
				"path", textAPIV1Documents,
				"error", gomock.Cond(func(err error) bool {
					return apperr.Is(err, apperr.CodeInvalidInput) &&
						strings.Contains(err.Error(), "proto: decode error")
				}),
			).Times(1)

			opts = append(opts, jsonapi.WithLogger(logger))
		}

		inner := http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			w.WriteHeader(http.StatusInternalServerError)

			_, _ = w.Write([]byte(`{"code":2,"message":"proto: decode error at byte 3"}`))
		})
		rec := httptest.NewRecorder()
		req := httptest.NewRequestWithContext(
			t.Context(), http.MethodGet, textAPIV1Documents, http.NoBody,
		)
		jsonapi.Middleware(inner, docRoutes(), opts...).ServeHTTP(rec, req)

		assert.Equal(t, http.StatusBadRequest, rec.Result().StatusCode)
	}
}

// TestMiddleware_ErrorPointerFollowsRouteBodyField tests that a handler's field violation
// is addressed relative to the route's body field.
//
// Why this test is important:
//   - The violation names a field of the request message, but the caller wrote that
//     field's content as the resource's attributes; the middleware is the one place that
//     knows the matched route, so it must hand the route's body field to the codec.
//
// What it tests:
//   - on a route whose body field is "document", a 400 carrying a BadRequest violation on
//     "document.title" is answered with source.pointer /data/attributes/title.
func TestMiddleware_ErrorPointerFollowsRouteBodyField(t *testing.T) {
	t.Parallel()

	cfg := docRoutes()
	for i := range cfg.Routes {
		cfg.Routes[i].BodyField = "document"
	}

	inner := http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusBadRequest)

		_, _ = w.Write([]byte(`{"code":3,"message":"invalid input","details":[` +
			`{"@type":"type.googleapis.com/google.rpc.BadRequest","fieldViolations":[` +
			`{"field":"document.title","description":"too long"}]}]}`))
	})
	rec := httptest.NewRecorder()
	req := httptest.NewRequestWithContext(
		t.Context(), http.MethodGet, textAPIV1Documents, http.NoBody,
	)
	jsonapi.Middleware(inner, cfg).ServeHTTP(rec, req)

	errObj := firstErrorObject(t, rec.Body.Bytes())
	source := asType[map[string]any](t, errObj["source"])
	assert.Equal(t, "/data/attributes/title", source["pointer"])
}

// TestMiddleware_UnparseableBodyPassthrough tests that a non-JSON success body on a
// matched route is passed through unchanged.
//
// Why this test is important:
//   - A handler may emit a non-JSON payload (e.g. a raw text/health blob); the
//     middleware must not corrupt or drop it, only skip transformation.
//
// What it tests:
//   - A matched LIST route whose inner body is not valid JSON is returned
//     verbatim with the inner status.
func TestMiddleware_UnparseableBodyPassthrough(t *testing.T) {
	t.Parallel()

	raw := []byte("[this is not json")
	inner := http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set(textContentType, textMediaApplication)
		w.WriteHeader(http.StatusOK)

		_, _ = w.Write(raw)
	})
	handler := jsonapi.Middleware(inner, docRoutes())

	rec := httptest.NewRecorder()
	req := httptest.NewRequestWithContext(
		t.Context(),
		http.MethodGet,
		textAPIV1Documents,
		http.NoBody,
	)
	req.Header.Set("Accept", textMediaApplication)
	handler.ServeHTTP(rec, req)

	res := rec.Result()
	body, err := io.ReadAll(res.Body)
	require.NoError(t, err)
	assert.Equal(t, http.StatusOK, res.StatusCode)
	assert.Equal(t, raw, body, "an unparseable body is passed through unchanged")
}

// TestTransformCollection_PreservesNonObjectItems tests that a collection whose
// items are not JSON objects keeps those items verbatim in the data array.
//
// Why this test is important:
//   - A repeated scalar field (or a mixed array) must not be dropped or crash the
//     transform; JSON:API's data array carries whatever the upstream returned when an
//     element cannot be shaped into a resource object.
//
// What it tests:
//   - TransformCollection preserves a non-object element as-is while still shaping the
//     object elements into resource objects.
func TestTransformCollection_PreservesNonObjectItems(t *testing.T) {
	t.Parallel()

	cfg := codec.ResourceConfig{
		Type:          textUsers,
		CollectionKey: textUsers,
		SingleKey:     "",
		PaginationKey: "",
	}
	body := map[string]any{
		textUsers: []any{
			"scalar-item",
			map[string]any{textID: "1", textEmail: "a@b.test"},
		},
	}

	result := codec.TransformCollection(body, cfg, "/api/v1/demo/users")

	data, found := result[textData].([]any)
	require.True(t, found)
	require.Len(t, data, wantDataLen)
	assert.Equal(t, "scalar-item", data[0], "a non-object item is preserved verbatim")

	obj, found := data[1].(map[string]any)
	require.True(t, found)
	assert.Equal(t, textUsers, obj[textType])
	assert.Equal(t, "1", obj[textID])
}

const (
	// casesBindingError is an element of a literal in
	// TestMiddleware_ReclassifiesVanguardBindingError.
	casesBindingError = 13

	// casesError is an element of a literal in
	// TestMiddleware_ReclassifiesVanguardBindingError.
	casesError = 2

	// wantDataLen is the expected data len.
	wantDataLen = 2
)
