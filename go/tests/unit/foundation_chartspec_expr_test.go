package unit_test

import (
	"errors"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/chartspec"
)

const (
	// exprNPS is the Net Promoter Score over the promoter, detractor and answer counts.
	exprNPS = "100 * (sum(promoters) - sum(detractors)) / sum(count)"
	// exprRatio is a plain ratio of two sums.
	exprRatio = "sum(a)/sum(b)"
	// exprPrefix starts every expression rejection's message.
	exprPrefix = "chartspec: expression:"
	// exprPromoters is the promoter count of the worked NPS example.
	exprPromoters = 7.0
	// exprDetractors is the detractor count of the worked NPS example.
	exprDetractors = 4.0
	// exprAnswers is the answer count of the worked NPS example.
	exprAnswers = 14.0
	// exprWantNPS is 100 * (7 - 4) / 14.
	exprWantNPS = 21.428571428571427
	// exprTolerance is the float comparison slack.
	exprTolerance = 1e-9
	// fieldPromoters is the promoter-count measure.
	fieldPromoters = "promoters"
	// fieldDetractors is the detractor-count measure.
	fieldDetractors = "detractors"
	// fieldCount is the answer-count measure.
	fieldCount = "count"
	// npsSegment is the respondent-segment dimension of the interview cube.
	npsSegment = "segment_1"
	// exprCountSum is the answer count as a derived measure of its own.
	exprCountSum = "sum(count)"
)

// exprSum builds the sum(name) reference an expression input resolves to.
func exprSum(name string) types.FieldRef {
	return types.FieldRef{Name: name, Agg: types.AggSum, Expr: ""}
}

// exprLookup answers an expression input from a map keyed by FieldRef.Key.
func exprLookup(values map[string]float64) func(types.FieldRef) (float64, bool) {
	return func(ref types.FieldRef) (float64, bool) {
		v, ok := values[ref.Key()]

		return v, ok
	}
}

// exprValidCases are expressions ParseExpr accepts.
func exprValidCases() []string {
	return []string{exprNPS, exprRatio, "-sum(a)", "(sum(a))", "2.5*avg(x)", "sum(a)*1e3"}
}

// exprInvalidCases are expressions ParseExpr refuses.
func exprInvalidCases() []string {
	return []string{
		"a", "sum(a,b)", "sum(a.b)", "foo(a)", "count_distinct(a)", "sum(sum(a))",
		`"x"`, "a[0]", "1+2", "", "sum(a)+" + strings.Repeat("1", chartspec.MaxExprLen),
		"sum(a) % 2", "sum(a) == 1", "sum(type)", "sum(a...)", "sum(a)+1i",
		"sum(a)*1_000", "sum(a)*0x10", "sum(a)*0x1p-2", "sum(a)*0o17", "sum(a)*0b11",
	}
}

// TestChartspecExpr_ParseAcceptsOnlyArithmeticOverAggregates tests chartspec.ParseExpr.
//
// Why this test is important:
//   - A derived measure is text a chart author types; the whitelist is what keeps it
//     a closed arithmetic over the cube's own aggregates, so nothing else (a call, an
//     index, a comparison, a nested aggregate) can reach evaluation
//
// What it tests:
//   - the NPS expression, a ratio, a negation, a parenthesised call, a scaled average
//     and an exponent-form decimal parse; a bare field, a two-argument or dotted call,
//     an unknown or count_distinct aggregate, a nested aggregate, a string, an index, a
//     constants-only expression, empty text, text over MaxExprLen, modulo, a comparison,
//     a Go keyword input, a variadic call, an imaginary literal and a non-decimal number
//     (digit separators, hex, hex float, octal, binary) are each CodeInvalidInput with
//     the "chartspec: expression:" prefix and no wrapped cause, so the raw parser
//     message never reaches the caller.
func TestChartspecExpr_ParseAcceptsOnlyArithmeticOverAggregates(t *testing.T) {
	t.Parallel()

	for _, text := range exprValidCases() {
		_, err := chartspec.ParseExpr(text)
		require.NoError(t, err, text)
	}

	for _, text := range exprInvalidCases() {
		_, err := chartspec.ParseExpr(text)
		require.Error(t, err, text)
		assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err), text)
		assert.Contains(t, err.Error(), exprPrefix, text)
		assert.NoError(t, errors.Unwrap(err), text)
	}
}

// TestChartspecExpr_EvalIsNullOnFailure tests chartspec.Expr.Eval and Refs.
//
// Why this test is important:
//   - A derived value is computed after the group-by from the row's own aggregates; a
//     zero divisor or a missing input must come back as no value, never as Inf, NaN
//     or a silent zero a chart would draw
//
// What it tests:
//   - the NPS of 7 promoters and 4 detractors in 14 answers is 21.43…; a zero answer
//     count and a missing input each give (0, false); and the inputs of
//     sum(a)+sum(a)/sum(b) are sum(a) then sum(b), once each.
func TestChartspecExpr_EvalIsNullOnFailure(t *testing.T) {
	t.Parallel()

	nps, err := chartspec.ParseExpr(exprNPS)
	require.NoError(t, err)

	values := map[string]float64{
		exprSum(fieldPromoters).Key():  exprPromoters,
		exprSum(fieldDetractors).Key(): exprDetractors,
		exprSum(fieldCount).Key():      exprAnswers,
	}
	got, valid := nps.Eval(exprLookup(values))
	require.True(t, valid)
	assert.InDelta(t, exprWantNPS, got, exprTolerance)

	values[exprSum(fieldCount).Key()] = 0
	got, valid = nps.Eval(exprLookup(values))
	assert.False(t, valid)
	assert.InDelta(t, 0, got, 0)

	delete(values, exprSum(fieldPromoters).Key())

	_, valid = nps.Eval(exprLookup(values))
	assert.False(t, valid)

	shared, err := chartspec.ParseExpr("sum(a)+sum(a)/sum(b)")
	require.NoError(t, err)
	assert.Equal(t, []types.FieldRef{exprSum("a"), exprSum("b")}, shared.Refs())
}

// FuzzParseExpr tests chartspec.ParseExpr on arbitrary text.
//
// Why this test is important:
//   - ParseExpr reads text from a saved spec; it must refuse anything outside the
//     whitelist without panicking, and whatever it accepts must be answerable
//
// What it tests:
//   - no input panics, and every accepted expression names at least one input, none
//     of them count_distinct.
func FuzzParseExpr(f *testing.F) {
	for _, text := range append(exprValidCases(), exprInvalidCases()...) {
		f.Add(text)
	}

	f.Fuzz(func(t *testing.T, text string) {
		parsed, err := chartspec.ParseExpr(text)
		if err != nil {
			return
		}

		require.NotEmpty(t, parsed.Refs())

		for _, ref := range parsed.Refs() {
			assert.NotEqual(t, types.AggCountDistinct, ref.Agg)
		}
	})
}
