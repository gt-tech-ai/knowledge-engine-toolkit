package unit_test

import (
	"math"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/settings"
)

const (
	// stSetMin and stSetMax bound the whole-number set under test.
	stSetMin = 1
	stSetMax = 100

	// stFifty, stEighty and stNinety are whole numbers inside the set's bounds.
	stFifty  = 50
	stEighty = 80
	stNinety = 90

	// stNine is a whole number that orders below stFifty by value and above it as text.
	stNine = 9
)

// stNumbers builds a list value of numbers.
func stNumbers(items ...float64) *structpb.Value {
	values := make([]*structpb.Value, len(items))
	for at, item := range items {
		values[at] = structpb.NewNumberValue(item)
	}

	return structpb.NewListValue(&structpb.ListValue{Values: values})
}

// TestSettings_IntegerSetNormalizesAndRefuses tests the whole-number set codec.
//
// Why this test is important:
//   - A set of whole numbers is stored, folded and compared as numbers; a fraction, a
//     string or a number out of bounds that got past the codec would be folded as a
//     member nobody declared.
//
// What it tests:
//   - Normalize sorts ascending and drops duplicates; the empty list stays empty and is
//     the default; the codec is named integer_set; -0 is stored as 0, as Python
//     folds it.
//   - It refuses a non-list, a string item, a fraction, NaN, and an item below the
//     minimum or above the maximum, each with CodeInvalidInput.
//   - Compare orders lists element-wise by number.
func TestSettings_IntegerSetNormalizesAndRefuses(t *testing.T) {
	t.Parallel()

	codec := settings.IntegerSet(stSetMin, stSetMax)
	assert.Equal(t, "integer_set", codec.Name)
	assert.Equal(t, []any{}, codec.Default.AsInterface())

	got, err := codec.Normalize(stNumbers(stEighty, stFifty, stEighty))
	require.NoError(t, err)
	assert.Equal(t, []any{float64(stFifty), float64(stEighty)}, got.AsInterface())

	zero, err := settings.IntegerSet(-stSetMax, stSetMax).
		Normalize(stNumbers(math.Copysign(0, -1)))
	require.NoError(t, err)
	assert.False(t, math.Signbit(zero.GetListValue().GetValues()[0].GetNumberValue()))

	empty, err := codec.Normalize(stNumbers())
	require.NoError(t, err)
	assert.Equal(t, []any{}, empty.AsInterface())

	refused := map[string]*structpb.Value{
		"not a list":    structpb.NewNumberValue(stFifty),
		"a string item": stStrings("50"),
		"a fraction":    stNumbers(stFraction),
		"NaN":           stNumbers(math.NaN()),
		"below minimum": stNumbers(stSetMin - 1),
		"above maximum": stNumbers(stSetMax + 1),
	}

	for name, value := range refused {
		_, err = codec.Normalize(value)
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), stNamedErr, name, err)
	}

	assert.Negative(t, codec.Compare(stNumbers(stFifty), stNumbers(stEighty)))
	assert.Negative(t, codec.Compare(stNumbers(stNine), stNumbers(stFifty)))
	assert.Zero(t, codec.Compare(stNumbers(stFifty), stNumbers(stFifty)))
}

// TestSettings_OptionalBoolNormalizesAndOrders tests the boolean that may be unset.
//
// Why this test is important:
//   - An unset boolean differs from false: it means no one has decided, and the
//     registry default carries it. A codec that turned null into false, or accepted a
//     string, would store a decision no one made.
//
// What it tests:
//   - Normalize accepts true, false and null and refuses "true" and 1 with
//     CodeInvalidInput; the default is null and the codec is named optional_bool.
//   - Compare orders null below false and false below true.
func TestSettings_OptionalBoolNormalizesAndOrders(t *testing.T) {
	t.Parallel()

	codec := settings.OptionalBool()
	unset, falseValue := structpb.NewNullValue(), structpb.NewBoolValue(false)
	trueValue := stTrue()

	assert.Equal(t, "optional_bool", codec.Name)
	assert.Nil(t, codec.Default.AsInterface())

	for _, value := range []*structpb.Value{unset, falseValue, trueValue} {
		got, err := codec.Normalize(value)
		require.NoError(t, err)
		assert.Equal(t, value.AsInterface(), got.AsInterface())
	}

	for _, value := range []*structpb.Value{
		structpb.NewStringValue("true"), structpb.NewNumberValue(1),
	} {
		_, err := codec.Normalize(value)
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "%v: %v", value, err)
	}

	assert.Negative(t, codec.Compare(unset, falseValue))
	assert.Negative(t, codec.Compare(falseValue, trueValue))
	assert.Zero(t, codec.Compare(unset, structpb.NewNullValue()))
}

// TestSettings_KeyReadsNumberSetsAndOptionalBooleans tests the two new typed readers.
//
// Why this test is important:
//   - Product code reads a whole-number set as []int64 and an unset-able boolean as
//     *bool; a reader that returned strings, or false for unset, would hand callers a
//     value the store never held.
//
// What it tests:
//   - A Key over IntsValue reads a resolved [80, 50] as []int64{50, 80} and refuses a
//     string list with CodeInvalidInput.
//   - OptionalBoolValue reads null as nil, true and false as pointers to them, and
//     refuses a string with CodeInvalidInput.
func TestSettings_KeyReadsNumberSetsAndOptionalBooleans(t *testing.T) {
	t.Parallel()

	key := settings.NewKey(stList, settings.IntsValue)
	resolved := stResolvedFor(stList, stNumbers(stEighty, stFifty))

	got, err := key.Get(&resolved)
	require.NoError(t, err)
	assert.Equal(t, []int64{stFifty, stEighty}, got)

	mistyped := stResolvedFor(stList, stStrings(stItemA))

	_, err = key.Get(&mistyped)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "string list: %v", err)

	unset, err := settings.OptionalBoolValue(structpb.NewNullValue())
	require.NoError(t, err)
	assert.Nil(t, unset)

	for _, want := range []bool{false, true} {
		flag, readErr := settings.OptionalBoolValue(structpb.NewBoolValue(want))
		require.NoError(t, readErr)

		if assert.NotNil(t, flag) {
			assert.Equal(t, want, *flag)
		}
	}

	_, err = settings.OptionalBoolValue(structpb.NewStringValue("true"))
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "string: %v", err)
}
