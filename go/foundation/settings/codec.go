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

// Integer is a whole number within [minimum, maximum], defaulting to def.
func Integer(minimum, maximum, def int64) *types.SettingsCodec {
	const name = "integer"

	return &types.SettingsCodec{
		Default: structpb.NewNumberValue(float64(def)),
		Normalize: func(value *structpb.Value) (*structpb.Value, error) {
			number, err := numberIn(name, value, float64(minimum), float64(maximum))
			if err != nil {
				return nil, err
			}

			if number != math.Trunc(number) {
				return nil, invalid(name, "not a whole number")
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
