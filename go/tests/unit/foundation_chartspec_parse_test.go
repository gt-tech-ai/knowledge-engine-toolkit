package unit_test

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/chartspec"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/listquery"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
)

// chartCubeMap is the allow-list of the genai_calls test cube: three dimensions, a
// time field and two measures with their permitted aggregates.
func chartCubeMap() *listquery.Map {
	return listquery.NewMap().Add(
		listquery.String(textTeam),
		listquery.String(textWorkspace),
		listquery.String(textModel),
		new(listquery.Time("ts")).AsTime(),
		new(
			listquery.Float(textTokensIn),
		).AsMeasure(types.AggSum, types.AggAvg, types.AggMax),
		new(listquery.Float("duration_s")).AsMeasure(types.AggAvg, types.AggP95),
	)
}

// validSpecJSON is a spec exercising every wire member.
const validSpecJSON = `{
  "cube": "genai_calls",
  "rows": {"op": "cross", "args": [{"field": "team"}, {"field": "model"}]},
  "columns": {"field": "tokens_in", "agg": "sum"},
  "detail": [{"field": "workspace"}],
  "encodings": {"color": {"field": "model"}},
  "filter": {"$eq": {"team": "t-1"}},
  "sort": [{"field": "sum(tokens_in)", "desc": true}],
  "time_range": {"from": "2026-10-01T00:00:00Z", "to": "2026-10-09T00:00:00Z"},
  "grain": "day",
  "mark": "bar"
}`

// TestChartSpecParse_AcceptsValidSpec tests that a well-formed spec parses into the
// typed ChartSpec and re-serializes to equivalent JSON.
//
// Why this test is important:
//   - The browser, the API bridge and the analytics service exchange this JSON; a
//     member dropped on the way through would silently change the chart
//
// What it tests:
//   - every member is decoded (shelf tree, detail, encodings, sort, range, grain, mark)
//   - the filter is compiled into a listquery FilterClause on "team"
//   - marshalling the parsed spec and parsing it again yields the same spec
func TestChartSpecParse_AcceptsValidSpec(t *testing.T) {
	t.Parallel()

	spec, err := chartspec.Parse([]byte(validSpecJSON), chartCubeMap())
	require.NoError(t, err)

	assert.Equal(t, textGenaiCalls, spec.Cube)
	assert.Equal(t, types.AlgebraCross, spec.Rows.Op)
	assert.Equal(
		t,
		&types.FieldRef{Name: textTeam, Agg: "", Expr: ""},
		spec.Rows.Args[0].Field,
	)
	assert.Equal(
		t,
		&types.FieldRef{Name: textTokensIn, Agg: types.AggSum, Expr: ""},
		spec.Columns.Field,
	)
	assert.Equal(
		t,
		[]types.FieldRef{{Name: textWorkspace, Agg: "", Expr: ""}},
		spec.Detail,
	)
	assert.Equal(
		t,
		&types.FieldRef{Name: textModel, Agg: "", Expr: ""},
		spec.Encodings.Color,
	)
	assert.Equal(
		t,
		[]types.OrderField{
			fixtures.Build(func(row *types.OrderField) {
				row.Field = textSumInputCount
				row.Desc = true
			}),
		},
		spec.Sort,
	)
	assert.Equal(t, types.GrainDay, spec.Grain)
	assert.Equal(t, types.MarkBar, spec.Mark)
	assert.Equal(
		t,
		types.FilterClause{
			Field:    textTeam,
			Operator: types.OpEq,
			Value:    textT1,
			Join:     nil,
		},
		spec.Filter,
	)

	again, err := spec.Wire()
	require.NoError(t, err)

	reparsed, err := chartspec.Parse(again, chartCubeMap())
	require.NoError(t, err)
	assert.Equal(t, spec, reparsed)
}

// nested wraps a leaf in depth cross operators.
func nested(depth int) string {
	return strings.Repeat(
		`{"op":"cross","args":[`,
		depth,
	) + `{"field":"team"}` + strings.Repeat(
		`]}`,
		depth,
	)
}

// TestChartSpecParse_RejectsWithCodedInvalidInput tests that every class of bad spec is
// rejected with CodeInvalidInput rather than dropped or panicking.
//
// Why this test is important:
//   - The spec arrives from the browser; the allow-list is the only thing between
//     it and the store, so an unknown field or aggregate must never reach a query
//
// What it tests:
//   - an unknown field, a disallowed aggregate, an aggregate on a dimension, a
//     measure without an aggregate, an over-deep shelf (9 levels), a group-by
//     (detail) on an undeclared or non-dimension field, an unknown operator, grain
//     or mark, an inverted time range, a bad filter field, a sort on an unknown
//     key, on a raw (un-aggregated) measure or on a dimension on no shelf, and a
//     nil allow-list are each a CodeInvalidInput error; a shelf of depth 8 is
//     accepted
func TestChartSpecParse_RejectsWithCodedInvalidInput(t *testing.T) {
	t.Parallel()

	cases := map[string]string{
		textUnknownField: `{"cube":"genai_calls","rows":{"field":"cost"}}`,
		"disallowed aggregate": `{"cube":"genai_calls","rows":{"field":"tokens_in","agg":"` +
			`p99"}}`,
		"aggregate on dimension": `{"cube":"genai_calls","rows":{"field":"team","agg":"sum"}}`,
		"measure without agg":    `{"cube":"genai_calls","rows":{"field":"tokens_in"}}`,
		"over-deep nesting": `{"cube":"genai_calls","rows":` + nested(
			nestedInput,
		) + `}`,
		"undeclared group-by":   `{"cube":"genai_calls","detail":[{"field":"region"}]}`,
		"group-by on a measure": `{"cube":"genai_calls","detail":[{"field":"tokens_in"}]}`,
		textUnknownOperator: `{"cube":"genai_calls","rows":{"op":"join","args":[{"field` +
			`":"team"}]}}`,
		"operator without args": `{"cube":"genai_calls","rows":{"op":"cross","args":[]}}`,
		"unknown grain":         `{"cube":"genai_calls","grain":"fortnight"}`,
		"unknown mark":          `{"cube":"genai_calls","mark":"pie"}`,
		"inverted time range": `{"cube":"genai_calls","time_range":{"from":"2026-10-09T00` +
			`:00:00Z","to":"2026-10-01T00:00:00Z"}}`,
		"bad filter field":    `{"cube":"genai_calls","filter":{"$eq":{"secret":"x"}}}`,
		"sort on unknown key": `{"cube":"genai_calls","sort":[{"field":"avg(tokens_in)"}]}`,
		"sort on raw measure": `{"cube":"genai_calls","rows":{"field":"team"},"sort":[{"f` +
			`ield":"tokens_in"}]}`,
		"sort off the shelves": `{"cube":"genai_calls","rows":{"field":"team"},"sort":[{"f` +
			`ield":"model"}]}`,
		"missing cube":   `{"rows":{"field":"team"}}`,
		"malformed JSON": `{"cube":`,
	}
	for name, body := range cases {
		_, err := chartspec.Parse([]byte(body), chartCubeMap())
		require.Error(t, err, name)
		assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err), name)
	}

	_, err := chartspec.Parse(
		[]byte(`{"cube":"genai_calls","rows":`+nested(7)+`}`),
		chartCubeMap(),
	)
	require.NoError(t, err, "depth 8 is within the limit")

	_, err = chartspec.Parse(
		[]byte(`{"cube":"genai_calls","rows":{"field":"team"}}`),
		nil,
	)
	assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err), "nil allow-list")
}

// npsCubeMap is an interview-shaped allow-list: a segment dimension and the promoter,
// detractor and answer counts as sum-only measures.
func npsCubeMap() *listquery.Map {
	return listquery.NewMap().Add(
		listquery.String(npsSegment),
		new(listquery.Float(fieldPromoters)).AsMeasure(types.AggSum),
		new(listquery.Float(fieldDetractors)).AsMeasure(types.AggSum),
		new(listquery.Float(fieldCount)).AsMeasure(types.AggSum),
	)
}

// npsSpec is an interview spec whose columns are the NPS expression and whose rows,
// detail and encodings are the given JSON members (each with a leading comma, or "").
func npsSpec(members string) string {
	return `{"cube":"interview_answers","columns":` + npsDerived(exprNPS) + members + "}"
}

// npsDerived is the JSON of a derived field over the expression text.
func npsDerived(text string) string {
	return `{"expr":"` + text + `"}`
}

// npsRows is the rows member placing the derived field over text.
func npsRows(text string) string {
	return `,"rows":` + npsDerived(text)
}

// npsEncoding is the encodings member putting the field JSON value on channel.
func npsEncoding(channel, value string) string {
	return `,"encodings":{"` + channel + `":` + value + "}"
}

// TestChartSpecParse_DerivedRefs tests the allow-list check of derived measures.
//
// Why this test is important:
//   - An expression names its own inputs; without the check an input could reach the
//     store unlisted, or a derived value could be grouped or scaled by as if it were a
//     field
//
// What it tests:
//   - the NPS spec parses, with a derived label
//   - an unknown input, a dimension input, a disallowed aggregate, count_distinct,
//     expr together with field, a derived detail entry and a derived color, size or
//     shape encoding are each CodeInvalidInput naming the field or expression, and a
//     sort key naming the derived expression is CodeInvalidInput at Parse, as Compile
//     would refuse it
//   - Parse leaves a typed caller's spec unchanged.
func TestChartSpecParse_DerivedRefs(t *testing.T) {
	t.Parallel()

	countSum := npsDerived(exprCountSum)
	label := npsEncoding("label", countSum)
	spec, err := chartspec.Parse([]byte(npsSpec(label)), npsCubeMap())
	require.NoError(t, err)
	assert.Equal(t, exprNPS, spec.Columns.Field.Key())

	cases := map[string]string{
		"nope":           npsRows("sum(nope)"),
		npsSegment:       npsRows("sum(" + npsSegment + ")"),
		"avg":            npsRows("avg(promoters)"),
		"count_distinct": npsRows("count_distinct(promoters)"),
		"sets expr only": npsEncoding("label", `{"field":"count","expr":"sum(count)"}`),
		"detail":         `,"detail":[` + countSum + `]`,
		"color":          npsEncoding("color", countSum),
		"size":           npsEncoding("size", countSum),
		"shape":          npsEncoding("shape", countSum),
		"sort key":       `,"sort":[{"field":"` + exprNPS + `"}]`,
	}

	for want, members := range cases {
		_, parseErr := chartspec.Parse([]byte(npsSpec(members)), npsCubeMap())
		require.Error(t, parseErr, want)
		assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(parseErr), want)
		assert.Contains(t, parseErr.Error(), want)
	}

	typed := spec

	_, err = chartspec.Validate(&typed, npsCubeMap())
	require.NoError(t, err)
	assert.Equal(t, spec, typed)
}

// TestParse_StructuredFilterEqualsGrammarFilter tests that a spec whose filter is built
// as a FilterNode tree and one whose filter arrives as grammar JSON compile to the same
// Plan.
//
// Why this test is important:
//   - A list endpoint and a chart share one filter core; a structured client (the
//     typed filter bar) and a grammar client must not get different queries for the
//     same predicate
//
// What it tests:
//   - the FilterNode-built spec round-trips through the wire form into the same tree
//   - both specs parse and compile to deep-equal Plans, filter included
func TestParse_StructuredFilterEqualsGrammarFilter(t *testing.T) {
	t.Parallel()

	tree := &types.FilterNode{
		And: []types.FilterNode{
			{
				Clause: &types.FilterNodeClause{
					Field: textTeam,
					Op:    types.OpEq,
					Value: textT1,
				},
				And: nil,
				Or:  nil,
			},
			{
				Clause: &types.FilterNodeClause{
					Field: textModel, Op: types.OpIn, Value: []any{"m-1", "m-2"},
				},
				And: nil,
				Or:  nil,
			},
		},
		Clause: nil,
		Or:     nil,
	}
	built := fixtures.Build(func(row *types.ChartSpec) {
		row.Cube = textGenaiCalls
		row.Rows = leaf(textTeam, types.AggNone)
		row.Columns = leaf(textTokensIn, types.AggSum)
		row.FilterTree = tree
	})
	builtJSON, err := built.Wire()
	require.NoError(t, err)

	const grammarJSON = `{"cube":"genai_calls","rows":{"field":"team"},
	  "columns":{"field":"tokens_in","agg":"sum"},
	  "filter":{"$and":[{"$eq":{"team":"t-1"}},{"$in":{"model":["m-1","m-2"]}}]}}`

	fromTree, err := chartspec.Parse(builtJSON, chartCubeMap())
	require.NoError(t, err)

	fromGrammar, err := chartspec.Parse([]byte(grammarJSON), chartCubeMap())
	require.NoError(t, err)
	assert.Equal(t, tree, fromTree.FilterTree)

	treePlan, err := chartspec.Compile(&fromTree, chartCube())
	require.NoError(t, err)

	grammarPlan, err := chartspec.Compile(&fromGrammar, chartCube())
	require.NoError(t, err)
	assert.Equal(t, grammarPlan, treePlan)
	assert.NotNil(t, treePlan.Query.Filter)
}

// TestChartSpecValidate_MatchesParse tests validating an already-decoded spec.
//
// Why this test is important:
//   - A service mapping a proto spec validates the typed value directly; if Validate
//     drifted from Parse, a spec refused on one path would be stored on the other.
//
// What it tests:
//   - Validate of the decoded valid spec returns what Parse returns, filter compiled.
//   - A shelf node carrying both a field and an operator, which JSON cannot express,
//     is CodeInvalidInput.
func TestChartSpecValidate_MatchesParse(t *testing.T) {
	t.Parallel()

	parsed, err := chartspec.Parse([]byte(validSpecJSON), chartCubeMap())
	require.NoError(t, err)

	var decoded types.ChartSpec

	require.NoError(t, json.Unmarshal([]byte(validSpecJSON), &decoded))

	validated, err := chartspec.Validate(&decoded, chartCubeMap())
	require.NoError(t, err)
	assert.Equal(t, parsed, validated)

	decoded.Rows = &types.AlgebraExpr{
		Op:    types.AlgebraCross,
		Field: &types.FieldRef{Name: textTeam, Agg: "", Expr: ""},
		Args:  nil,
	}
	_, err = chartspec.Validate(&decoded, chartCubeMap())
	assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err))
}

const (
	// nestedInput is the depth passed to nested in
	// TestChartSpecParse_RejectsWithCodedInvalidInput.
	nestedInput = 9
)
