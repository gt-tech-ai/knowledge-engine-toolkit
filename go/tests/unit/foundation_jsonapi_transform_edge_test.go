package unit_test

import (
	"encoding/json"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	codec "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/jsonapi"
)

// TestTransformError_BodyFallbacks tests the error transformer's fallback
// branches for missing/malformed bodies and non-curated status codes.
//
// Why this test is important:
//   - Error responses are the contract clients rely on to react to failures. The
//     generated client types "code" and "status" as required, so every path —
//     including a teapot status or a body that never parsed — must still emit
//     both, or the client's non-optional field would be undefined at runtime.
//
// What it tests:
//   - Any status stringifies into "status" without consulting a lookup table.
//   - An empty or unparseable body yields code "unknown" and OMITS "detail"
//     entirely (rather than substituting a placeholder message).
//   - A parseable body overrides code and supplies detail.
func TestTransformError_BodyFallbacks(t *testing.T) {
	t.Parallel()

	tests := testTransformErrorBodyFallbacksTable()
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			t.Parallel()

			var doc map[string]any

			require.NoError(
				t,
				json.Unmarshal(
					codec.TransformError(testCase.status, testCase.body),
					&doc,
				),
			)

			errs, ok := doc[textErrors].([]any)
			require.True(t, ok)
			require.Len(t, errs, 1)

			statusByName := asType[map[string]any](t, errs[0])
			assert.Equal(t, testCase.wantCode, statusByName["code"])
			assert.Equal(t, testCase.wantStatus, statusByName[textStatus])

			if testCase.wantDetail == "" {
				assert.NotContains(t, statusByName, "detail")
			} else {
				assert.Equal(t, testCase.wantDetail, statusByName["detail"])
			}

			assert.NotContains(t, statusByName, textTitle)
		})
	}
}

// testTransformErrorBodyFallbacksRow is one row of testTransformErrorBodyFallbacksTable.
type testTransformErrorBodyFallbacksRow struct {
	name       string
	wantCode   string
	wantStatus string
	wantDetail string // "" means the member must be absent
	body       []byte
	status     int
}

// testTransformErrorBodyFallbacksTable builds the table TestTransformError_BodyFallbacks
// runs.
func testTransformErrorBodyFallbacksTable() []testTransformErrorBodyFallbacksRow {
	return []testTransformErrorBodyFallbacksRow{
		{
			name:       "uncurated status still stringifies",
			status:     statusTable,
			wantCode:   textUnknown,
			wantStatus: "418",
			wantDetail: "",
			body:       nil,
		},
		{
			name:       "status with no http.StatusText still stringifies",
			status:     statusFallbacksTable,
			wantCode:   textUnknown,
			wantStatus: "599",
			wantDetail: "",
			body:       nil,
		},
		{
			name:       "unparseable body keeps defaults",
			status:     statusBodyFallbacksTable,
			body:       []byte(textNotStructured),
			wantCode:   textUnknown,
			wantStatus: text400,
			wantDetail: "",
		},
		{
			name:       "body with empty message omits detail",
			status:     statusErrorBodyFallbacksTable,
			body:       []byte(`{"code":"internal","message":""}`),
			wantCode:   textInternal,
			wantStatus: "500",
			wantDetail: "",
		},
		{
			name:       "parsed body overrides code+detail",
			status:     statusTransformErrorBodyFallbacksTable,
			body:       []byte(`{"code":"not_found","message":"gone"}`),
			wantCode:   "not_found",
			wantStatus: text404,
			wantDetail: textGone,
		},
	}
}

// TestTransformResource_Fallbacks tests the single/collection transformers'
// non-resource and malformed-shape branches.
//
// Why this test is important:
//   - Action endpoints return status (not a resource) and protobuf omits empty
//     collections; if the transformer mis-handled these it would emit an invalid
//     JSON:API document (no data/meta/errors) or drop the payload.
//
// What it tests:
//   - A body without the single key becomes a meta-only document; a non-map single
//     value passes through; a missing collection key yields an empty data array; a
//     non-array collection value passes through.
func TestTransformResource_Fallbacks(t *testing.T) {
	t.Parallel()

	cfg := codec.ResourceConfig{
		Type:          textUsers,
		SingleKey:     textUser,
		CollectionKey: textUsers,
		PaginationKey: "",
	}

	// No single key → meta-only document (action endpoint response).
	meta := codec.TransformSingleResource(map[string]any{"sent": 5.0}, cfg, "")
	assert.Equal(t, map[string]any{textMeta: map[string]any{"sent": 5.0}}, meta)

	// Single value not a map → passed through unchanged.
	notMap := map[string]any{textUser: textScalar}
	assert.Equal(t, notMap, codec.TransformSingleResource(notMap, cfg, ""))

	// Missing collection key → empty data array (not a fallback to the body).
	empty := codec.TransformCollection(map[string]any{}, cfg, "")
	assert.Equal(t, []any{}, empty[textData])

	// Collection value not an array → passed through unchanged.
	badColl := map[string]any{textUsers: textScalar}
	assert.Equal(t, badColl, codec.TransformCollection(badColl, cfg, ""))

	// Resource present WITH a self link and extra sibling fields → data object,
	// links.self, and the extras collected into meta (the GetCurrentUser shape).
	full := codec.TransformSingleResource(
		map[string]any{
			textUser:       map[string]any{textID: "1", textEmail: textABCom},
			"currentOrgId": "o1",
		}, cfg, "/api/users/1",
	)
	assert.Equal(t, "/api/users/1", asType[map[string]any](t, full["links"])["self"])
	assert.Equal(t, map[string]any{"currentOrgId": "o1"}, full[textMeta])

	data := asType[map[string]any](t, full[textData])
	assert.Equal(t, textUsers, data[textType])
	assert.Equal(t, "1", data[textID])
}

// TestTransformCollection_CopiesResponseMembersIntoMeta tests that a list response's
// members beside the collection and the pagination reach a REST caller in meta.
//
// Why this test is important:
//   - a list RPC can answer more than its page (a summary of the whole selection, the
//     latest event, a count); dropping those members gave a REST caller less than a
//     gRPC caller of the same RPC, with no error to say so.
//
// What it tests:
//   - a scalar, a message and a repeated member are copied into meta under their proto
//     JSON names, beside the pagination counts, and none reaches data;
//   - a pagination count keeps its value when a member shares its name;
//   - a response with no extra members keeps meta to the pagination counts, and one
//     with neither has no meta.
func TestTransformCollection_CopiesResponseMembersIntoMeta(t *testing.T) {
	t.Parallel()

	cfg := codec.ResourceConfig{
		Type: textUsers, SingleKey: textUser, CollectionKey: textUsers,
		PaginationKey: textPagination,
	}
	users := []any{map[string]any{textID: "1"}, map[string]any{textID: "2"}}
	total := float64(len(users))
	page := map[string]any{textTotalCount: total, "nextPageToken": ""}
	summary := map[string]any{"totalCostUsd": "1.50", "queries": "3"}

	doc := codec.TransformCollection(map[string]any{
		textUsers: users, textPagination: page, "rejectedLastHour": "4",
		"summary": summary, "warnings": []any{"stale"}, textTotalCount: 9.0,
	}, cfg, "/api/users")

	assert.Equal(t, map[string]any{
		textTotalCount: total, "rejectedLastHour": "4", "summary": summary,
		"warnings": []any{"stale"},
	}, doc[textMeta])
	assert.Len(t, asType[[]any](t, doc[textData]), len(users))

	plain := codec.TransformCollection(
		map[string]any{textUsers: users, textPagination: page}, cfg, "/api/users",
	)
	assert.Equal(t, map[string]any{textTotalCount: total}, plain[textMeta])

	bare := codec.TransformCollection(map[string]any{textUsers: users}, cfg, "")
	assert.NotContains(t, bare, textMeta)
}

const (
	// statusBodyFallbacksTable is the status field in
	// testTransformErrorBodyFallbacksTable.
	statusBodyFallbacksTable = 400

	// statusErrorBodyFallbacksTable is the status field in
	// testTransformErrorBodyFallbacksTable.
	statusErrorBodyFallbacksTable = 500

	// statusFallbacksTable is the status field in testTransformErrorBodyFallbacksTable.
	statusFallbacksTable = 599

	// statusTable is the status field in testTransformErrorBodyFallbacksTable.
	statusTable = 418

	// statusTransformErrorBodyFallbacksTable is the status field in
	// testTransformErrorBodyFallbacksTable.
	statusTransformErrorBodyFallbacksTable = 404
)
