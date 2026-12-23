package unit_test

import (
	"strconv"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/listquery"
)

// inOperands returns n string operands for an in/not_in clause.
func inOperands(n int) []any {
	out := make([]any, n)
	for i := range out {
		out[i] = "v" + strconv.Itoa(i)
	}

	return out
}

// inClause is a single in/not_in comparison on the status field over values.
func inClause(operator types.FilterOperator, values []any) types.FilterNode {
	return types.FilterNode{
		Clause: &types.FilterNodeClause{Field: textStatus, Op: operator, Value: values},
		And:    nil,
		Or:     nil,
	}
}

// inCapCase is one TestParse_InOperandCap case.
type inCapCase struct {
	// name labels the subtest.
	name string

	// operator is in or not_in.
	operator types.FilterOperator

	// limit is the cap given to the Map (≤ 0 is the default).
	limit int

	// size is the operand count.
	size int

	// wantErr is whether the clause is refused.
	wantErr bool
}

// inCapCases returns every TestParse_InOperandCap case, for in and for not_in.
func inCapCases() []inCapCase {
	const smallCap = 3

	base := []inCapCase{
		{name: "empty", limit: smallCap, size: 0, wantErr: false, operator: ""},
		{
			name:     "at the cap",
			limit:    smallCap,
			size:     smallCap,
			wantErr:  false,
			operator: "",
		},
		{
			name: "one over the cap", limit: smallCap, size: smallCap + 1,
			wantErr: true, operator: "",
		},
		{name: "default empty", limit: 0, size: 0, wantErr: false, operator: ""},
		{
			name: "default at the cap", limit: 0, size: listquery.DefaultMaxInOperands,
			wantErr: false, operator: "",
		},
		{
			name: "default one over the cap", limit: -1,
			size: listquery.DefaultMaxInOperands + 1, wantErr: true, operator: "",
		},
	}

	out := make([]inCapCase, 0, 2*len(base))

	for _, operator := range []types.FilterOperator{types.OpIn, types.OpNotIn} {
		for _, inCase := range base {
			out = append(out, inCapCase{
				name:     inCase.name + " " + string(operator),
				operator: operator,
				limit:    inCase.limit,
				size:     inCase.size,
				wantErr:  inCase.wantErr,
			})
		}
	}

	return out
}

// TestParse_InOperandCap tests the cap on the operand count of an in/not_in clause.
//
// Why this test is important:
//   - An in/not_in array is the one client operand whose size the parser did not bound:
//     a crafted filter with a million values reaches the store as a million bind
//     parameters (over the driver's limit, or a plan the database cannot cache). The cap
//     turns it into an ordinary CodeInvalidInput that names the limit, before any
//     operand is decoded.
//
// What it tests:
//   - with a Map capped at 3 and with the default cap, an in and a not_in array at the
//     cap parse, one over is CodeInvalidInput naming the cap, and an empty array still
//     parses (a matches-nothing clause); a non-positive cap means the default.
func TestParse_InOperandCap(t *testing.T) {
	t.Parallel()

	for _, inCase := range inCapCases() {
		t.Run(inCase.name, func(t *testing.T) {
			t.Parallel()

			fieldMap := testFilterMap().WithMaxInOperands(inCase.limit)

			got, err := listquery.ParseFilter(
				fieldMap,
				inClause(inCase.operator, inOperands(inCase.size)),
			)
			if inCase.wantErr {
				require.Error(t, err)
				assert.True(t, apperr.Is(err, apperr.CodeInvalidInput))
				assert.Contains(t, err.Error(), strconv.Itoa(fieldMap.MaxInOperands()))

				return
			}

			require.NoError(t, err)

			clause, ok := got.(types.FilterClause)
			require.True(t, ok)
			assert.Len(t, clause.Value, inCase.size)
		})
	}
}

// TestFilterMap_MaxInOperands tests how a Map resolves its in/not_in operand cap.
//
// Why this test is important:
//   - A consumer wires the cap from config; a zero (unset) value must mean the default,
//     never "no values allowed", or every in filter would be refused.
//
// What it tests:
//   - a new Map and a non-positive cap report DefaultMaxInOperands; a positive cap is
//     reported as set.
func TestFilterMap_MaxInOperands(t *testing.T) {
	t.Parallel()

	const custom = 50

	assert.Equal(t, listquery.DefaultMaxInOperands, listquery.NewMap().MaxInOperands())
	assert.Equal(
		t,
		listquery.DefaultMaxInOperands,
		listquery.NewMap().WithMaxInOperands(0).MaxInOperands(),
	)
	assert.Equal(t, custom, listquery.NewMap().WithMaxInOperands(custom).MaxInOperands())
}
