package unit_test

import (
	"math"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/execution/ops"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
)

// TestOps_FillInput tests that FillInput completes a partial input the way the MapInput
// operation does for its own front-ends.
//
// Why this test is important:
//   - A composite that runs an operation's procedure directly (preflight's test members)
//     bypasses the MapInput operation, so the rows would read an unbound variable for
//     every input the caller omitted — a CEL `!go && !python` over an absent `python`
//     fails the run. Filling through the same function keeps the two paths identical.
//
// What it tests:
//   - An omitted flag gets its declared default, else its type's zero; an omitted
//     argument gets ""; the rest argument gets no items; a sent JSON number is coerced
//     to the flag's int type and a sent value is otherwise kept.
func TestOps_FillInput(t *testing.T) {
	t.Parallel()

	flags := []types.FlagSpec{
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = "coverage-threshold"
			row.Type = types.FlagInt
			row.Default = defaultNumber
		}),
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textGoLower
			row.Type = types.FlagBool
		}),
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textChanged
			row.Type = types.FlagStrings
		}),
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textEnv
			row.Type = types.FlagString
		}),
	}
	args := types.ArgSpec{Names: []string{"overlay"}, Rest: textPaths, Min: 0}

	statusByName := map[string]any{
		textGoLower:          true,
		textEnv:              textStaging,
		"coverage_threshold": wantCoverageThreshold,
	}
	require.NoError(t, ops.FillInput(flags, args, statusByName))

	assert.Equal(t, map[string]any{
		"coverage_threshold": 40,
		textGoLower:          true,
		textChanged:          []string{},
		textEnv:              textStaging,
		"overlay":            "",
		textPaths:            []string{},
	}, statusByName)
}

const (
	// wantCoverageThreshold is the value for "coverage_threshold" in TestOps_FillInput.
	wantCoverageThreshold = 40.0

	// defaultNumber is the value assigned to row.Default in TestOps_FillInput.
	defaultNumber = 80
)

const (
	// lossyIntField is the int flag's field in the lossy-number tests.
	lossyIntField = "rate"

	// lossyCountField is the int flag that receives an int64.
	lossyCountField = "count"

	// lossyDurationField is the duration flag's field in the lossy-number tests.
	lossyDurationField = "wait"

	// lossyHalf is a fractional number no int flag can hold.
	lossyHalf = 1.5

	// lossyNegativeHalf is a negative fractional number.
	lossyNegativeHalf = -2.5

	// lossyHuge is a whole number outside the int range.
	lossyHuge = 1e19

	// lossyWhole is a whole float64 an int flag reads as 2.
	lossyWhole = 2.0

	// lossyWholeDefault is a whole float64 default an int flag reads as 3.
	lossyWholeDefault = 3.0

	// lossyWholeInt is lossyWhole read as an int.
	lossyWholeInt = 2

	// lossyWholeDefaultInt is lossyWholeDefault read as an int.
	lossyWholeDefaultInt = 3

	// lossyInt64 is an int64 value that passes through unchanged.
	lossyInt64 = int64(7)

	// lossyNanos is 1.5 s in nanoseconds, as a float64.
	lossyNanos = 1.5e9

	// lossyMinInt is math.MinInt as a float64, the smallest value WholeInt accepts.
	lossyMinInt = -9.223372036854775808e18

	// lossyTwoTo63 is math.MaxInt as written, which as a float64 is 2^63.
	lossyTwoTo63 = 9.223372036854775807e18
)

// noArgs is an input with no positional arguments.
func noArgs() types.ArgSpec {
	return types.ArgSpec{Names: nil, Rest: "", Min: 0}
}

// lossyFlag builds one flag of the given type and default for the lossy-number tests.
func lossyFlag(field, flagType string, def any) types.FlagSpec {
	return fixtures.Build(func(row *types.FlagSpec) {
		row.Name = field
		row.Type = flagType
		row.Default = def
	})
}

// TestOps_FillInputRefusesALossyNumber tests that FillInput refuses a number its flag
// cannot hold exactly.
//
// Why this test is important:
//   - JSON decodes every number as a float64; truncating 1.5 to 1 for an int flag runs
//     the operation with a value nobody sent, while the CLI refuses the same input
//
// What it tests:
//   - an int flag refuses 1.5, -2.5, 1e19 and NaN with CodeInvalidInput naming the
//     field, reads 2.0 as the int 2 and keeps an int64 unchanged
//   - a duration flag refuses 1.5 ns and reads 1.5e9 as 1.5 s
func TestOps_FillInputRefusesALossyNumber(t *testing.T) {
	t.Parallel()

	for _, testCase := range lossyRefusals() {
		t.Run(testCase.name, func(t *testing.T) {
			t.Parallel()

			field := testCase.flag.FlagField()
			input := map[string]any{field: testCase.value}
			err := ops.FillInput([]types.FlagSpec{testCase.flag}, noArgs(), input)
			require.Error(t, err)
			assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), err.Error())
			assert.Contains(t, err.Error(), field)
		})
	}

	accepted := map[string]any{
		lossyIntField:      lossyWhole,
		lossyCountField:    lossyInt64,
		lossyDurationField: lossyNanos,
	}
	require.NoError(t, ops.FillInput([]types.FlagSpec{
		lossyFlag(lossyIntField, types.FlagInt, nil),
		lossyFlag(lossyCountField, types.FlagInt, nil),
		lossyFlag(lossyDurationField, types.FlagDuration, nil),
	}, noArgs(), accepted))
	assert.Equal(t, lossyWholeInt, accepted[lossyIntField])
	assert.Equal(t, lossyInt64, accepted[lossyCountField])
	assert.Equal(t, 1500*time.Millisecond, accepted[lossyDurationField])
}

// TestOps_FillInputRefusesALossyDefault tests that FillInput refuses a declared default
// its flag cannot hold exactly.
//
// Why this test is important:
//   - A YAML default of 1.5 for an int flag would otherwise run every call with a
//     truncated 1 nobody declared.
//
// What it tests:
//   - an int default of 1.5 is refused naming the default; a default of 3.0 reads as 3
func TestOps_FillInputRefusesALossyDefault(t *testing.T) {
	t.Parallel()

	err := ops.FillInput(
		[]types.FlagSpec{lossyFlag(lossyIntField, types.FlagInt, lossyHalf)},
		noArgs(), map[string]any{},
	)
	require.Error(t, err)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), err.Error())
	assert.Contains(t, err.Error(), "default")

	withDefault := map[string]any{}
	require.NoError(t, ops.FillInput(
		[]types.FlagSpec{lossyFlag(lossyIntField, types.FlagInt, lossyWholeDefault)},
		noArgs(), withDefault,
	))
	assert.Equal(t, lossyWholeDefaultInt, withDefault[lossyIntField])
}

// lossyRefusal is one number a flag cannot hold exactly.
type lossyRefusal struct {
	value any
	name  string
	flag  types.FlagSpec
}

// lossyRefusals are the numbers an int or duration flag refuses.
func lossyRefusals() []lossyRefusal {
	return []lossyRefusal{
		{
			name: "int fraction", flag: lossyFlag(lossyIntField, types.FlagInt, nil),
			value: lossyHalf,
		},
		{
			name:  "int negative fraction",
			flag:  lossyFlag(lossyIntField, types.FlagInt, nil),
			value: lossyNegativeHalf,
		},
		{
			name: "int huge", flag: lossyFlag(lossyIntField, types.FlagInt, nil),
			value: lossyHuge,
		},
		{
			name: "int NaN", flag: lossyFlag(lossyIntField, types.FlagInt, nil),
			value: math.NaN(),
		},
		{
			name:  "duration fraction",
			flag:  lossyFlag(lossyDurationField, types.FlagDuration, nil),
			value: lossyHalf,
		},
	}
}

// TestOps_WholeInt tests the bounds of the whole-number check.
//
// Why this test is important:
//   - float64(math.MaxInt) rounds up to 2^63, which overflows an int; an inclusive
//     upper bound would wrap it to math.MinInt instead of refusing it
//
// What it tests:
//   - math.MinInt as a float64 is accepted; 2^63, +Inf and the string "3" are refused;
//     an int passes through
func TestOps_WholeInt(t *testing.T) {
	t.Parallel()

	got, fits := ops.WholeInt(lossyMinInt)
	assert.True(t, fits)
	assert.Equal(t, math.MinInt, got)

	for _, value := range []any{lossyTwoTo63, math.Inf(1), "3"} {
		_, fits = ops.WholeInt(value)
		assert.False(t, fits, value)
	}

	got, fits = ops.WholeInt(lossyWantInt)
	assert.True(t, fits)
	assert.Equal(t, lossyWantInt, got)
}

// lossyWantInt is an int WholeInt passes through.
const lossyWantInt = 42
