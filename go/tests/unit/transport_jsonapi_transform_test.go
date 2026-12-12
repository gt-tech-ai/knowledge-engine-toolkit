package unit_test

import (
	"encoding/json"
	"net/http"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	codec "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/jsonapi"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/transport/jsonapi"
)

// ---------------------------------------------------------------------------
// TransformSingleResource
// ---------------------------------------------------------------------------

// TestTransformSingleResource tests how a single-resource body is converted to a JSON:API
// resource document and how it degrades.
//
// Why this test is important:
//   - This transform defines the resource-object contract (id lifted out,
//     everything else under attributes, a self link). The fallbacks matter too:
//     action responses without the resource key must become valid meta documents
//     rather than malformed ones, so the output is always spec-conformant.
//
// What it tests:
//   - Success: data.type/id are set, other fields move to attributes (id absent
//     there), and links.self is populated.
//   - A resource carrying only an id still gets an (empty) attributes object, which
//     the generated OpenAPI marks required.
//   - Missing resource key wraps the remaining fields as meta.
//   - A non-map value under the resource key falls back to the original body.
func TestTransformSingleResource(t *testing.T) {
	t.Parallel()

	cfg := codec.ResourceConfig{
		Type:          textUsers,
		SingleKey:     textUser,
		CollectionKey: "",
		PaginationKey: "",
	}

	t.Run("success", func(t *testing.T) {
		t.Parallel()

		body := map[string]any{
			textUser: map[string]any{
				textID:          "123",
				textEmail:       "test@example.com",
				"displayName":   "Test User",
				textActiveLower: true,
			},
		}

		result := codec.TransformSingleResource(body, cfg, "/api/v1/demo/users/123")

		data, found := result[textData].(map[string]any)
		require.True(t, found, "expected data key")
		assert.Equal(t, textUsers, data[textType])
		assert.Equal(t, "123", data[textID])

		attrs, found := data["attributes"].(map[string]any)
		require.True(t, found, "expected attributes")
		assert.Equal(t, "test@example.com", attrs[textEmail])
		assert.Equal(t, "Test User", attrs["displayName"])
		assert.Equal(t, true, attrs[textActiveLower])
		assert.Nil(t, attrs[textID], "id must not appear in attributes")

		links, found := result["links"].(map[string]any)
		require.True(t, found, "expected links")
		assert.Equal(t, "/api/v1/demo/users/123", links["self"])
	})

	testTransformSingleResourceIDOnly(t, cfg)
}

// testTransformSingleResourceIDOnly continues TestTransformSingleResource: idonly.
func testTransformSingleResourceIDOnly(t *testing.T, cfg codec.ResourceConfig) {
	t.Helper()

	t.Run("id-only resource still carries attributes", func(t *testing.T) {
		t.Parallel()

		body := map[string]any{textUser: map[string]any{textID: "123"}}

		result := codec.TransformSingleResource(body, cfg, "/api/v1/demo/users/123")

		data, ok := result[textData].(map[string]any)
		require.True(t, ok, "expected data key")

		attrs, ok := data["attributes"].(map[string]any)
		require.True(t, ok, "attributes must be present even when the resource has none")
		assert.Empty(t, attrs)
	})

	t.Run("missing key wraps as meta", func(t *testing.T) {
		t.Parallel()

		body := map[string]any{textOther: textValue}
		result := codec.TransformSingleResource(body, cfg, "/test")
		meta, ok := result[textMeta].(map[string]any)
		require.True(t, ok, "expected meta key")
		assert.Equal(t, textValue, meta[textOther])
	})

	t.Run("non-map value falls back", func(t *testing.T) {
		t.Parallel()

		body := map[string]any{textUser: "not-a-map"}
		result := codec.TransformSingleResource(body, cfg, "/test")
		assert.Equal(t, body, result)
	})
}

// ---------------------------------------------------------------------------
// TransformCollection
// ---------------------------------------------------------------------------

// TestTransformCollection tests how a list body becomes a JSON:API collection, including
// pagination and empty cases.
//
// Why this test is important:
//   - Collections must always present data as an array and surface paging so
//     clients can iterate; a subtle bug (omitting the next link, or null instead
//     of [] when protobuf drops an empty repeated field) would break iteration.
//
// What it tests:
//   - Success: data is an array of resource objects, meta.totalCount is mapped,
//     and links.self/next reflect the path and page token.
//   - The bounded-count "N+" estimate flag (totalIsEstimate) is forwarded into meta
//     when present, and omitted otherwise — so a REST client can render "10,000+".
//   - An explicitly empty collection yields an empty data array with a self link.
//   - A missing collection key (protobuf omits empty repeateds) is treated as an
//     empty array, not a fallback.
func TestTransformCollection(t *testing.T) {
	t.Parallel()

	cfg := codec.ResourceConfig{
		Type:          textUsers,
		CollectionKey: textUsers,
		PaginationKey: textPagination,
		SingleKey:     "",
	}

	t.Run("success with pagination", func(t *testing.T) {
		t.Parallel()

		body := map[string]any{
			textUsers: []any{
				map[string]any{textID: "1", textEmail: textABCom},
				map[string]any{textID: "2", textEmail: "c@d.com"},
			},
			textPagination: map[string]any{
				"nextPageToken": "tok123",
				textTotalCount:  float64(45),
			},
		}

		result := codec.TransformCollection(body, cfg, "/api/v1/demo/users")

		data, found := result[textData].([]any)
		require.True(t, found)
		assert.Len(t, data, 2)

		first := asType[map[string]any](t, data[0])
		assert.Equal(t, textUsers, first[textType])
		assert.Equal(t, "1", first[textID])

		meta, found := result[textMeta].(map[string]any)
		require.True(t, found)
		assert.InDelta(t, float64(45), meta[textTotalCount], 0)

		links, found := result["links"].(map[string]any)
		require.True(t, found)
		assert.Equal(t, "/api/v1/demo/users", links["self"])
		assert.Equal(t, "/api/v1/demo/users?page_token=tok123", links["next"])

		// The exact-count case carries no estimate flag (protojson omits the default
		// false).
		_, hasEstimate := meta["totalIsEstimate"]
		assert.False(t, hasEstimate, "an exact total must not advertise an estimate")
	})

	testTransformCollectionOverCap(t, cfg)
}

// testTransformCollectionOverCap continues TestTransformCollection: over cap.
func testTransformCollectionOverCap(t *testing.T, cfg codec.ResourceConfig) {
	t.Helper()

	t.Run("over-cap total forwards the estimate flag", func(t *testing.T) {
		t.Parallel()

		body := map[string]any{
			textUsers: []any{map[string]any{textID: "1", textEmail: textABCom}},
			textPagination: map[string]any{
				textTotalCount:    float64(10000),
				"totalIsEstimate": true,
			},
		}

		result := codec.TransformCollection(body, cfg, "/api/v1/demo/users")

		meta, ok := result[textMeta].(map[string]any)
		require.True(t, ok)
		assert.InDelta(t, float64(10000), meta[textTotalCount], 0)
		assert.Equal(
			t,
			true,
			meta["totalIsEstimate"],
			"the N+ estimate flag must reach the client",
		)
	})

	testTransformCollectionEmpty(t, cfg)
}

// testTransformCollectionEmpty continues testTransformCollectionOverCap: empty.
func testTransformCollectionEmpty(t *testing.T, cfg codec.ResourceConfig) {
	t.Helper()

	t.Run("empty collection", func(t *testing.T) {
		t.Parallel()

		body := map[string]any{
			textUsers: []any{},
		}

		result := codec.TransformCollection(body, cfg, "/api/v1/demo/users")

		data, ok := result[textData].([]any)
		require.True(t, ok)
		assert.Empty(t, data)

		links, ok := result["links"].(map[string]any)
		require.True(t, ok)
		assert.Equal(t, "/api/v1/demo/users", links["self"])
	})

	t.Run("missing collection key treated as empty", func(t *testing.T) {
		t.Parallel()

		// Protobuf omits empty repeated fields, so we get just pagination.
		body := map[string]any{
			textPagination: map[string]any{},
		}

		result := codec.TransformCollection(body, cfg, "/api/v1/demo/users")

		data, ok := result[textData].([]any)
		require.True(t, ok)
		assert.Empty(t, data)

		links, ok := result["links"].(map[string]any)
		require.True(t, ok)
		assert.Equal(t, "/api/v1/demo/users", links["self"])
	})
}

// ---------------------------------------------------------------------------
// TransformError
// ---------------------------------------------------------------------------

// TestTransformError tests that Connect/Vanguard error bodies become JSON:API error
// objects across status codes and bad input.
//
// Why this test is important:
//   - This is the uniform failure contract clients parse; the machine code and
//     status string must be correct and always present, and the transform must
//     stay robust when the upstream body is unparseable or empty so errors never
//     become a second, malformed error.
//
// What it tests:
//   - A parseable Connect error maps code/status/detail.
//   - The status string mirrors the HTTP status for a non-404 code.
//   - An unparseable body still produces a 500 error with code "unknown".
//   - An empty body yields code/status with no "detail" member at all, rather
//     than a placeholder message.
//   - No "title" member is emitted on any path.
func TestTransformError(t *testing.T) {
	t.Parallel()

	t.Run("404 with connect error", func(t *testing.T) {
		t.Parallel()

		input := []byte(`{"code":"not_found","message":"user not found"}`)
		result := codec.TransformError(404, input)

		var parsed map[string]any

		require.NoError(t, json.Unmarshal(result, &parsed))

		errors, ok := parsed[textErrors].([]any)
		require.True(t, ok)
		require.Len(t, errors, 1)

		errObj := asType[map[string]any](t, errors[0])
		assert.Equal(t, "not_found", errObj["code"])
		assert.Equal(t, text404, errObj[textStatus])
		assert.Equal(t, textUserNotFound, errObj["detail"])
		assert.NotContains(t, errObj, textTitle)
	})

	t.Run("400 bad request", func(t *testing.T) {
		t.Parallel()

		input := []byte(`{"code":"invalid_argument","message":"email is required"}`)
		result := codec.TransformError(400, input)

		var parsed map[string]any

		require.NoError(t, json.Unmarshal(result, &parsed))

		errObj := asType[map[string]any](t, asType[[]any](t, parsed[textErrors])[0])
		assert.Equal(t, "invalid_argument", errObj["code"])
		assert.Equal(t, text400, errObj[textStatus])
		assert.Equal(t, "email is required", errObj["detail"])
	})

	testTransformErrorNumericCode(t)
}

// testTransformErrorNumericCode continues TestTransformError: numeric code.
func testTransformErrorNumericCode(t *testing.T) {
	t.Helper()

	// The live path: Vanguard renders a transcoded Connect/gRPC error as a
	// google.rpc.Status whose "code" is a NUMBER, so the numeric google.rpc.Code
	// must map to its canonical snake_case name — not degrade to "unknown" (the
	// defect this guards: every REST error otherwise lost its machine-readable code).
	t.Run("404 with numeric vanguard code maps to name", func(t *testing.T) {
		t.Parallel()

		input := []byte(`{"code":5,"message":"resource not found"}`)
		result := codec.TransformError(404, input)

		var parsed map[string]any

		require.NoError(t, json.Unmarshal(result, &parsed))

		errObj := asType[map[string]any](t, asType[[]any](t, parsed[textErrors])[0])
		assert.Equal(
			t,
			"not_found",
			errObj["code"],
			"numeric code 5 (NotFound) maps to the connect name",
		)
		assert.Equal(t, text404, errObj[textStatus])
		assert.Equal(t, "resource not found", errObj["detail"])
	})

	testTransformErrorOutOfRange(t)
}

// testTransformErrorOutOfRange continues TestTransformError: out of range.
func testTransformErrorOutOfRange(t *testing.T) {
	t.Helper()

	// An out-of-range numeric code has no canonical name, so it keeps the "unknown"
	// default rather than leaking a bare number as the machine-readable code.
	t.Run("out-of-range numeric code stays unknown", func(t *testing.T) {
		t.Parallel()

		input := []byte(`{"code":99,"message":"weird"}`)
		result := codec.TransformError(500, input)

		var parsed map[string]any

		require.NoError(t, json.Unmarshal(result, &parsed))

		errObj := asType[map[string]any](t, asType[[]any](t, parsed[textErrors])[0])
		assert.Equal(t, textUnknown, errObj["code"])
		assert.Equal(t, "500", errObj[textStatus])
	})

	t.Run("500 with unparseable body", func(t *testing.T) {
		t.Parallel()

		input := []byte(`not json`)
		result := codec.TransformError(500, input)

		var parsed map[string]any

		require.NoError(t, json.Unmarshal(result, &parsed))

		errObj := asType[map[string]any](t, asType[[]any](t, parsed[textErrors])[0])
		assert.Equal(t, textUnknown, errObj["code"])
		assert.Equal(t, "500", errObj[textStatus])
		assert.NotContains(t, errObj, "detail")
	})

	t.Run("empty body", func(t *testing.T) {
		t.Parallel()

		result := codec.TransformError(503, nil)

		var parsed map[string]any

		require.NoError(t, json.Unmarshal(result, &parsed))

		errObj := asType[map[string]any](t, asType[[]any](t, parsed[textErrors])[0])
		assert.Equal(t, textUnknown, errObj["code"])
		assert.Equal(t, "503", errObj[textStatus])
		assert.NotContains(t, errObj, "detail")
		assert.NotContains(t, errObj, textTitle)
	})
}

// TestTransformError_CarriesErrorInfo tests that a google.rpc.ErrorInfo in a Vanguard
// error body reaches the JSON:API error object's meta, and that a body with no ErrorInfo
// gets no meta.
//
// Why this test is important:
//   - A REST caller with no other channel (no JWT, no Connect client) can tell one
//     refusal from another only by the ErrorInfo's reason and domain; dropping the
//     details leaves it with the bare status code, which every refusal shares.
//   - meta is emitted only when an ErrorInfo is present, so an error without one keeps
//     the exact document it had before.
//
// What it tests:
//   - The body Vanguard writes for a PERMISSION_DENIED carrying ErrorInfo
//     {APP_NOT_ENTITLED, entitlements.example.com, app=interviews} becomes an error
//     object with code permission_denied, status 403 and meta.errorInfo holding that
//     reason, domain and metadata.
//   - A body whose only detail is another type (google.rpc.BadRequest), and a body with
//     no details, carry no meta member.
func TestTransformError_CarriesErrorInfo(t *testing.T) {
	t.Parallel()

	refused := []byte(`{"code":7,"message":"permission denied","details":[` +
		`{"@type":"type.googleapis.com/google.rpc.ErrorInfo","reason":"APP_NOT_ENTITLED",` +
		`"domain":"entitlements.example.com","metadata":{"app":"interviews"}}]}`)

	errObj := firstErrorObject(t, codec.TransformError(http.StatusForbidden, refused))
	assert.Equal(t, "permission_denied", errObj["code"])
	assert.Equal(t, "403", errObj[textStatus])
	assert.Equal(t, map[string]any{codec.MetaErrorInfo: map[string]any{
		"reason":   "APP_NOT_ENTITLED",
		textDomain: "entitlements.example.com",
		"metadata": map[string]any{"app": "interviews"},
	}}, errObj[textMeta])

	other := []byte(`{"code":3,"message":"bad","details":[` +
		`{"@type":"type.googleapis.com/google.rpc.BadRequest","fieldViolations":[]}]}`)
	assert.NotContains(t,
		firstErrorObject(t, codec.TransformError(http.StatusBadRequest, other)), textMeta)

	bare := []byte(`{"code":7,"message":"permission denied"}`)
	assert.NotContains(t,
		firstErrorObject(t, codec.TransformError(http.StatusForbidden, bare)), textMeta)
}

// TestTransformError_CarriesFieldViolation tests that each google.rpc.BadRequest field
// violation in a Vanguard error body becomes its own JSON:API error object whose
// source.pointer addresses the field in the request document.
//
// Why this test is important:
//   - A REST caller that PATCHes {data:{attributes:{allowedModels:[]}}} must be told
//     which attribute was refused, in the document it sent; the violation names the
//     proto request field ("policy.allowed_models"), which is neither camelCase nor
//     under the envelope, so the edge has to translate it using the route's body
//     field.
//
// What it tests:
//   - with body field "policy", "policy.allowed_models" becomes
//     /data/attributes/allowedModels;
//   - with body field "*", the same path -> /data/attributes/policy/allowedModels;
//   - one error object per violation, each with the violation's description as detail and
//     the ErrorInfo still in meta.errorInfo;
//   - a body whose BadRequest has no violations stays one error with no source.
func TestTransformError_CarriesFieldViolation(t *testing.T) {
	t.Parallel()

	refused := []byte(`{"code":3,"message":"invalid input","details":[` +
		`{"@type":"type.googleapis.com/google.rpc.ErrorInfo","reason":"BAD_FIELD",` +
		`"domain":"api.example.com"},` +
		`{"@type":"type.googleapis.com/google.rpc.BadRequest","fieldViolations":[` +
		`{"field":"policy.allowed_models","description":"must not be empty"},` +
		`{"field":"policy.name","description":"too long"}]}]}`)

	errs := func(opts ...codec.ErrorOption) []any {
		var parsed map[string]any

		out := codec.TransformError(http.StatusBadRequest, refused, opts...)
		require.NoError(t, json.Unmarshal(out, &parsed))

		return asType[[]any](t, parsed[textErrors])
	}
	pointer := func(item any) string {
		source := asType[map[string]any](t, asType[map[string]any](t, item)["source"])

		return asType[string](t, source["pointer"])
	}

	named := errs(codec.WithBodyField("policy"))
	require.Len(t, named, wantViolations)
	assert.Equal(t, "/data/attributes/allowedModels", pointer(named[0]))
	assert.Equal(t, "/data/attributes/name", pointer(named[1]))

	first := asType[map[string]any](t, named[0])
	assert.Equal(t, "must not be empty", first["detail"])
	assert.Equal(t, "invalid_argument", first["code"])
	assert.Contains(t, asType[map[string]any](t, first[textMeta]), codec.MetaErrorInfo)

	whole := errs(codec.WithBodyField("*"))
	assert.Equal(t, "/data/attributes/policy/allowedModels", pointer(whole[0]))

	bare := firstErrorObject(t, codec.TransformError(http.StatusBadRequest,
		[]byte(`{"code":3,"message":"bad","details":[`+
			`{"@type":"type.googleapis.com/google.rpc.BadRequest","fieldViolations":[]}]}`)))
	assert.NotContains(t, bare, "source")
}

// wantViolations is the number of field violations the test body carries.
const wantViolations = 2

// firstErrorObject decodes a JSON:API error document and returns its first error
// object.
func firstErrorObject(t *testing.T, doc []byte) map[string]any {
	t.Helper()

	var parsed map[string]any

	require.NoError(t, json.Unmarshal(doc, &parsed))

	return asType[map[string]any](t, asType[[]any](t, parsed[textErrors])[0])
}

// ---------------------------------------------------------------------------
// IsRESTRequest
// ---------------------------------------------------------------------------

// TestIsRESTRequest tests the protocol discriminator that decides whether a request gets
// JSON:API treatment.
//
// Why this test is important:
//   - This predicate is the single switch separating REST traffic (which is
//     transformed) from Connect/gRPC/gRPC-web (which must pass through); a wrong
//     answer here either corrupts binary RPC streams or fails to envelope real
//     REST responses.
//
// What it tests:
//   - A header-less request is REST, while requests with Connect-Protocol-Version
//     or an application/grpc or application/grpc-web content type are not.
func TestIsRESTRequest(t *testing.T) {
	t.Parallel()

	t.Run("plain request is REST", func(t *testing.T) {
		t.Parallel()

		r := fixtures.BuildRef(func(row *http.Request) {
			row.Header = http.Header{}
		})
		assert.True(t, jsonapi.IsRESTRequest(r))
	})

	t.Run("connect protocol is not REST", func(t *testing.T) {
		t.Parallel()

		r := fixtures.BuildRef(func(row *http.Request) {
			row.Header = http.Header{
				"Connect-Protocol-Version": []string{"1"},
			}
		})
		assert.False(t, jsonapi.IsRESTRequest(r))
	})

	t.Run("grpc is not REST", func(t *testing.T) {
		t.Parallel()

		r := fixtures.BuildRef(func(row *http.Request) {
			row.Header = http.Header{
				textContentType: []string{"application/grpc"},
			}
		})
		assert.False(t, jsonapi.IsRESTRequest(r))
	})

	t.Run("grpc-web is not REST", func(t *testing.T) {
		t.Parallel()

		r := fixtures.BuildRef(func(row *http.Request) {
			row.Header = http.Header{
				textContentType: []string{"application/grpc-web"},
			}
		})
		assert.False(t, jsonapi.IsRESTRequest(r))
	})
}
