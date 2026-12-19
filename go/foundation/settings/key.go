package settings

import (
	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// Key is a typed accessor for one key's resolved value.
type Key[T any] struct {
	// decode reads a value as T.
	decode func(value *structpb.Value) (T, error)

	// name is the key's name.
	name string
}

// NewKey returns the accessor for the key named name, reading values with decode.
func NewKey[T any](name string, decode func(value *structpb.Value) (T, error)) Key[T] {
	return Key[T]{decode: decode, name: name}
}

// Name is the key's name, for Engine.Resolve.
func (k Key[T]) Name() string { return k.name }

// Get reads resolved's value as T. A value resolved for another key, or a mistyped
// value, is CodeInvalidInput.
func (k Key[T]) Get(resolved *types.SettingsResolved) (T, error) {
	if resolved.Key != k.name {
		var zero T

		return zero, refuseKey(k.name, "read a value resolved for "+resolved.Key)
	}

	return k.decode(resolved.Value)
}

// IntValue reads a whole number.
func IntValue(value *structpb.Value) (int64, error) {
	normalized, err := Integer(minInt, maxInt, 0).Normalize(value)
	if err != nil {
		return 0, err
	}

	return int64(normalized.GetNumberValue()), nil
}

// FloatValue reads a number.
func FloatValue(value *structpb.Value) (float64, error) {
	if _, ok := value.GetKind().(*structpb.Value_NumberValue); !ok {
		return 0, invalid("number", "not a number")
	}

	return value.GetNumberValue(), nil
}

// BoolValue reads a boolean.
func BoolValue(value *structpb.Value) (bool, error) {
	normalized, err := Bool(false).Normalize(value)
	if err != nil {
		return false, err
	}

	return normalized.GetBoolValue(), nil
}

// StringValue reads a string.
func StringValue(value *structpb.Value) (string, error) {
	return stringOf("text", value)
}

// StringsValue reads a string set.
func StringsValue(value *structpb.Value) ([]string, error) {
	normalized, err := StringSet().Normalize(value)
	if err != nil {
		return nil, err
	}

	return stringsOf(normalized), nil
}

// IntsValue reads a set of whole numbers, ascending.
func IntsValue(value *structpb.Value) ([]int64, error) {
	normalized, err := IntegerSet(minInt, maxInt).Normalize(value)
	if err != nil {
		return nil, err
	}

	numbers := numbersOf(normalized)
	out := make([]int64, len(numbers))

	for at, number := range numbers {
		out[at] = int64(number)
	}

	return out, nil
}

// OptionalBoolValue reads a boolean that may be unset: null is nil.
func OptionalBoolValue(value *structpb.Value) (*bool, error) {
	normalized, err := OptionalBool().Normalize(value)
	if err != nil {
		return nil, err
	}

	return optionalBoolOf(normalized), nil
}

// optionalBoolOf reads a normalized optional boolean: nil when unset, else a pointer
// to a copy of the boolean.
func optionalBoolOf(value *structpb.Value) *bool {
	flag, ok := value.GetKind().(*structpb.Value_BoolValue)
	if !ok {
		return nil
	}

	out := flag.BoolValue

	return &out
}

// mantissaBits is the precision of a float64: every whole number up to 2^53 is exact.
const mantissaBits = 53

const (
	// minInt and maxInt bound IntValue and IntsValue to the whole numbers a float64
	// holds exactly.
	minInt = -(1 << mantissaBits)
	maxInt = 1 << mantissaBits
)
