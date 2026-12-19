package settings

import (
	"cmp"
	"math"
	"slices"
	"strings"

	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// invalid is the CodeInvalidInput a codec refuses a value with.
func invalid(codec, why string) error {
	return apperr.New(apperr.CodeInvalidInput, "settings: "+codec+" codec: "+why)
}

// numberIn reads a number value within [minimum, maximum]; NaN is refused.
func numberIn(
	codec string,
	value *structpb.Value,
	minimum, maximum float64,
) (float64, error) {
	number, ok := value.GetKind().(*structpb.Value_NumberValue)
	if !ok {
		return 0, invalid(codec, "not a number")
	}

	if math.IsNaN(number.NumberValue) {
		return 0, invalid(codec, "not a number")
	}

	if number.NumberValue < minimum || number.NumberValue > maximum {
		return 0, invalid(codec, "out of bounds")
	}

	return number.NumberValue, nil
}

// compareNumbers orders two number values.
func compareNumbers(a, b *structpb.Value) int {
	return cmp.Compare(a.GetNumberValue(), b.GetNumberValue())
}

// positiveZero is number with a zero as +0: -0 and 0 are one number, and JSON
// readers that parse -0 as the integer 0 must see the same value.
func positiveZero(number float64) float64 {
	if number == 0 {
		return 0
	}

	return number
}

// wholeIn reads a whole number within [minimum, maximum], a zero as +0; NaN and a
// fraction are refused.
func wholeIn(
	codec string,
	value *structpb.Value,
	minimum, maximum int64,
) (float64, error) {
	number, err := numberIn(codec, value, float64(minimum), float64(maximum))
	if err != nil {
		return 0, err
	}

	if number != math.Trunc(number) {
		return 0, invalid(codec, "not a whole number")
	}

	return positiveZero(number), nil
}

// Integer is a whole number within [minimum, maximum], defaulting to def.
func Integer(minimum, maximum, def int64) *types.SettingsCodec {
	const name = "integer"

	return &types.SettingsCodec{
		Default: structpb.NewNumberValue(float64(def)),
		Normalize: func(value *structpb.Value) (*structpb.Value, error) {
			number, err := wholeIn(name, value, minimum, maximum)
			if err != nil {
				return nil, err
			}

			return structpb.NewNumberValue(number), nil
		},
		Compare: compareNumbers,
		Name:    name,
	}
}

// Number is a number within [minimum, maximum], defaulting to def.
func Number(minimum, maximum, def float64) *types.SettingsCodec {
	const name = "number"

	return &types.SettingsCodec{
		Default: structpb.NewNumberValue(def),
		Normalize: func(value *structpb.Value) (*structpb.Value, error) {
			number, err := numberIn(name, value, minimum, maximum)
			if err != nil {
				return nil, err
			}

			return structpb.NewNumberValue(number), nil
		},
		Compare: compareNumbers,
		Name:    name,
	}
}

// boolRank orders false below true.
func boolRank(value *structpb.Value) int {
	if value.GetBoolValue() {
		return 1
	}

	return 0
}

// Bool is a boolean defaulting to def; false orders below true.
func Bool(def bool) *types.SettingsCodec {
	const name = "bool"

	return &types.SettingsCodec{
		Default: structpb.NewBoolValue(def),
		Normalize: func(value *structpb.Value) (*structpb.Value, error) {
			flag, ok := value.GetKind().(*structpb.Value_BoolValue)
			if !ok {
				return nil, invalid(name, "not a boolean")
			}

			return structpb.NewBoolValue(flag.BoolValue), nil
		},
		Compare: func(a, b *structpb.Value) int {
			return cmp.Compare(boolRank(a), boolRank(b))
		},
		Name: name,
	}
}

// optionalBoolRank orders null below false, and false below true.
func optionalBoolRank(value *structpb.Value) int {
	if !hasValue(value) {
		return -1
	}

	return boolRank(value)
}

// OptionalBool is a boolean that may be unset, defaulting to null (unset); Compare
// orders null below false, and false below true. A null entry value is no value: the
// default walk, the folds and the value check skip it as they skip an absent one, so
// it never shadows or binds, and the null rank orders only values a caller compares
// directly.
func OptionalBool() *types.SettingsCodec {
	const name = "optional_bool"

	return &types.SettingsCodec{
		Default: structpb.NewNullValue(),
		Normalize: func(value *structpb.Value) (*structpb.Value, error) {
			switch kind := value.GetKind().(type) {
			case *structpb.Value_NullValue:
				return structpb.NewNullValue(), nil
			case *structpb.Value_BoolValue:
				return structpb.NewBoolValue(kind.BoolValue), nil
			default:
				return nil, invalid(name, "not a boolean or null")
			}
		},
		Compare: func(a, b *structpb.Value) int {
			return cmp.Compare(optionalBoolRank(a), optionalBoolRank(b))
		},
		Name: name,
	}
}

// hasValue reports whether value is a value: a null, like a nil, is no value.
func hasValue(value *structpb.Value) bool {
	switch value.GetKind().(type) {
	case nil, *structpb.Value_NullValue:
		return false
	default:
		return true
	}
}

// stringOf reads a string value.
func stringOf(codec string, value *structpb.Value) (string, error) {
	text, ok := value.GetKind().(*structpb.Value_StringValue)
	if !ok {
		return "", invalid(codec, "not a string")
	}

	return text.StringValue, nil
}

// Enum is one of ranks, defaulting to def; values order by their place in ranks,
// lowest first.
func Enum(def string, ranks ...string) *types.SettingsCodec {
	const name = "enum"

	ranked := slices.Clone(ranks)

	return &types.SettingsCodec{
		Default: structpb.NewStringValue(def),
		Normalize: func(value *structpb.Value) (*structpb.Value, error) {
			text, err := stringOf(name, value)
			if err != nil {
				return nil, err
			}

			if !slices.Contains(ranked, text) {
				return nil, invalid(name, "not one of "+strings.Join(ranked, ", "))
			}

			return structpb.NewStringValue(text), nil
		},
		Compare: func(a, b *structpb.Value) int {
			return cmp.Compare(
				slices.Index(ranked, a.GetStringValue()),
				slices.Index(ranked, b.GetStringValue()),
			)
		},
		Name: name,
	}
}

// Text is a free string defaulting to def; "" is its empty value.
func Text(def string) *types.SettingsCodec {
	const name = "text"

	return &types.SettingsCodec{
		Default: structpb.NewStringValue(def),
		Normalize: func(value *structpb.Value) (*structpb.Value, error) {
			text, err := stringOf(name, value)
			if err != nil {
				return nil, err
			}

			return structpb.NewStringValue(text), nil
		},
		Compare: func(a, b *structpb.Value) int {
			return strings.Compare(a.GetStringValue(), b.GetStringValue())
		},
		Name: name,
	}
}

// StringSet is a set of strings, normalized to a sorted list without duplicates and
// defaulting to the empty set.
func StringSet() *types.SettingsCodec {
	const name = "string_set"

	return &types.SettingsCodec{
		Default: stringList(nil),
		Normalize: func(value *structpb.Value) (*structpb.Value, error) {
			list, ok := value.GetKind().(*structpb.Value_ListValue)
			if !ok {
				return nil, invalid(name, "not a list")
			}

			items := make([]string, 0, len(list.ListValue.GetValues()))
			for _, item := range list.ListValue.GetValues() {
				text, err := stringOf(name, item)
				if err != nil {
					return nil, err
				}

				items = append(items, text)
			}

			return stringList(items), nil
		},
		Compare: func(a, b *structpb.Value) int {
			return slices.Compare(stringsOf(a), stringsOf(b))
		},
		Name: name,
	}
}

// stringList builds a sorted, de-duplicated list value of items.
func stringList(items []string) *structpb.Value {
	sorted := slices.Clone(items)
	slices.Sort(sorted)

	sorted = slices.Compact(sorted)

	values := make([]*structpb.Value, len(sorted))
	for i, item := range sorted {
		values[i] = structpb.NewStringValue(item)
	}

	return structpb.NewListValue(&structpb.ListValue{Values: values})
}

// stringsOf reads the strings of a list value; any other value has none.
func stringsOf(value *structpb.Value) []string {
	items := value.GetListValue().GetValues()
	out := make([]string, 0, len(items))

	for _, item := range items {
		out = append(out, item.GetStringValue())
	}

	return out
}

// IntegerSet is a set of whole numbers within [minimum, maximum], normalized to an
// ascending list without duplicates and defaulting to the empty set.
func IntegerSet(minimum, maximum int64) *types.SettingsCodec {
	const name = "integer_set"

	return &types.SettingsCodec{
		Default: numberList(nil),
		Normalize: func(value *structpb.Value) (*structpb.Value, error) {
			list, ok := value.GetKind().(*structpb.Value_ListValue)
			if !ok {
				return nil, invalid(name, "not a list")
			}

			items := make([]float64, 0, len(list.ListValue.GetValues()))
			for _, item := range list.ListValue.GetValues() {
				number, err := wholeIn(name, item, minimum, maximum)
				if err != nil {
					return nil, err
				}

				items = append(items, number)
			}

			return numberList(items), nil
		},
		Compare: func(a, b *structpb.Value) int {
			return slices.Compare(numbersOf(a), numbersOf(b))
		},
		Name: name,
	}
}

// numberList builds an ascending, de-duplicated list value of items.
func numberList(items []float64) *structpb.Value {
	sorted := slices.Clone(items)
	slices.Sort(sorted)

	sorted = slices.Compact(sorted)

	values := make([]*structpb.Value, len(sorted))
	for i, item := range sorted {
		values[i] = structpb.NewNumberValue(item)
	}

	return structpb.NewListValue(&structpb.ListValue{Values: values})
}

// numbersOf reads the numbers of a list value; any other value has none.
func numbersOf(value *structpb.Value) []float64 {
	items := value.GetListValue().GetValues()
	out := make([]float64, 0, len(items))

	for _, item := range items {
		out = append(out, item.GetNumberValue())
	}

	return out
}

// listItems are the items of a list value; any other value has none. The slice is the
// value's own: a caller that changes it clones it first.
func listItems(value *structpb.Value) []*structpb.Value {
	return value.GetListValue().GetValues()
}

// compareItems orders two set items: numbers by value, strings by text, and a number
// before a string. Combine normalizes every entry through the key's codec first, so
// the sets it folds hold one kind and the last rule never decides a fold.
func compareItems(left, right *structpb.Value) int {
	leftNumber, leftIsNumber := left.GetKind().(*structpb.Value_NumberValue)
	rightNumber, rightIsNumber := right.GetKind().(*structpb.Value_NumberValue)

	switch {
	case leftIsNumber && rightIsNumber:
		return cmp.Compare(leftNumber.NumberValue, rightNumber.NumberValue)
	case leftIsNumber:
		return -1
	case rightIsNumber:
		return 1
	default:
		return strings.Compare(left.GetStringValue(), right.GetStringValue())
	}
}

// copyItem is a fresh copy of a set item, a number (a zero as +0) or a string.
func copyItem(item *structpb.Value) *structpb.Value {
	if number, ok := item.GetKind().(*structpb.Value_NumberValue); ok {
		return structpb.NewNumberValue(positiveZero(number.NumberValue))
	}

	return structpb.NewStringValue(item.GetStringValue())
}

// containsItem reports whether set holds an item equal to item by compareItems.
func containsItem(set []*structpb.Value, item *structpb.Value) bool {
	return slices.ContainsFunc(set, func(member *structpb.Value) bool {
		return compareItems(member, item) == 0
	})
}

// itemList builds a sorted list value of copies of items without duplicates, equal
// by compareItems (so -0 and 0 are one number).
func itemList(items []*structpb.Value) *structpb.Value {
	sorted := slices.Clone(items)
	slices.SortStableFunc(sorted, compareItems)

	sorted = slices.CompactFunc(sorted, func(a, b *structpb.Value) bool {
		return compareItems(a, b) == 0
	})

	values := make([]*structpb.Value, len(sorted))
	for i, item := range sorted {
		values[i] = copyItem(item)
	}

	return structpb.NewListValue(&structpb.ListValue{Values: values})
}
