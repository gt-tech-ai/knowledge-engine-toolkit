package docstore

import (
	"encoding/base64"
	"encoding/json"
	"math"
	"strconv"
	"unicode/utf8"

	"google.golang.org/protobuf/reflect/protoreflect"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

const (
	// decimalBase is the base of the decimal strings 64-bit integers are written as.
	decimalBase = 10

	// wideBits is the size of the 64-bit integers.
	wideBits = 64
)

// scalarEncoder renders one non-message value as a JSON value.
type scalarEncoder func(protoreflect.Value) any

// scalarDecoder reads one non-message value back from a JSON value.
type scalarDecoder func(any) (protoreflect.Value, error)

// scalarCodec converts the values of every non-message field kind, by kind. It is a
// table, built once per kind, so a new field kind is one entry, not another branch.
type scalarCodec struct {
	// encode renders a value of each kind.
	encode map[protoreflect.Kind]scalarEncoder

	// decode reads a value of each kind.
	decode map[protoreflect.Kind]scalarDecoder
}

// newScalarCodec returns the codec for every protobuf scalar kind. Numbers that JSON
// holds exactly (32-bit integers, enums, floats) are JSON numbers; 64-bit integers are
// decimal strings, bytes are base64, a float without a JSON form is a word, and a string
// that is not UTF-8 is wrapped.
func newScalarCodec() scalarCodec {
	signed := func(val protoreflect.Value) any { return val.Int() }
	unsigned := func(val protoreflect.Value) any { return val.Uint() }
	wideSigned := func(val protoreflect.Value) any {
		return strconv.FormatInt(val.Int(), decimalBase)
	}
	wideUnsigned := func(val protoreflect.Value) any {
		return strconv.FormatUint(val.Uint(), decimalBase)
	}
	float := func(val protoreflect.Value) any { return floatValue(val.Float()) }
	enum := func(val protoreflect.Value) any { return int64(val.Enum()) }

	return scalarCodec{
		encode: map[protoreflect.Kind]scalarEncoder{
			protoreflect.BoolKind:     func(val protoreflect.Value) any { return val.Bool() },
			protoreflect.EnumKind:     enum,
			protoreflect.Int32Kind:    signed,
			protoreflect.Sint32Kind:   signed,
			protoreflect.Sfixed32Kind: signed,
			protoreflect.Uint32Kind:   unsigned,
			protoreflect.Fixed32Kind:  unsigned,
			protoreflect.Int64Kind:    wideSigned,
			protoreflect.Sint64Kind:   wideSigned,
			protoreflect.Sfixed64Kind: wideSigned,
			protoreflect.Uint64Kind:   wideUnsigned,
			protoreflect.Fixed64Kind:  wideUnsigned,
			protoreflect.FloatKind:    float,
			protoreflect.DoubleKind:   float,
			protoreflect.StringKind: func(val protoreflect.Value) any {
				return stringValue(val.String())
			},
			protoreflect.BytesKind: func(val protoreflect.Value) any {
				return base64.StdEncoding.EncodeToString(val.Bytes())
			},
		},
		decode: map[protoreflect.Kind]scalarDecoder{
			protoreflect.BoolKind:     decodeBool,
			protoreflect.EnumKind:     numberDecoder(protoreflect.ValueOfEnum),
			protoreflect.Int32Kind:    numberDecoder(protoreflect.ValueOfInt32),
			protoreflect.Sint32Kind:   numberDecoder(protoreflect.ValueOfInt32),
			protoreflect.Sfixed32Kind: numberDecoder(protoreflect.ValueOfInt32),
			protoreflect.Uint32Kind:   numberDecoder(protoreflect.ValueOfUint32),
			protoreflect.Fixed32Kind:  numberDecoder(protoreflect.ValueOfUint32),
			protoreflect.Int64Kind:    decodeWideSigned,
			protoreflect.Sint64Kind:   decodeWideSigned,
			protoreflect.Sfixed64Kind: decodeWideSigned,
			protoreflect.Uint64Kind:   decodeWideUnsigned,
			protoreflect.Fixed64Kind:  decodeWideUnsigned,
			protoreflect.FloatKind:    floatDecoder(protoreflect.ValueOfFloat32),
			protoreflect.DoubleKind:   floatDecoder(protoreflect.ValueOfFloat64),
			protoreflect.StringKind:   decodeString,
			protoreflect.BytesKind:    decodeBytes,
		},
	}
}

// floatValue renders a float as a JSON number, or as a word when it has no JSON form.
func floatValue(num float64) any {
	switch {
	case math.IsNaN(num):
		return "NaN"
	case math.IsInf(num, 1):
		return "Infinity"
	case math.IsInf(num, -1):
		return "-Infinity"
	default:
		return num
	}
}

// stringValue renders a string as itself, or as a wrapped base64 object when it is not
// valid UTF-8 and JSON would corrupt it.
func stringValue(text string) any {
	if utf8.ValidString(text) {
		return text
	}

	return map[string]any{bytesMember: base64.StdEncoding.EncodeToString([]byte(text))}
}

// invalidValue is the error for a member whose JSON value does not fit its field.
func invalidValue(name string) error {
	return apperr.New(apperr.CodeInvalidInput,
		"docstore: member "+name+" has the wrong type")
}

// invalidNumber codes a number or base64 parse failure as invalid input.
func invalidNumber(err error) error {
	return apperr.Wrap(err, apperr.CodeInvalidInput, "docstore: invalid value")
}

// decodeBool reads a JSON bool.
func decodeBool(raw any) (protoreflect.Value, error) {
	flag, ok := raw.(bool)
	if !ok {
		return protoreflect.ValueOf(nil), invalidValue("bool")
	}

	return protoreflect.ValueOfBool(flag), nil
}

// numberDecoder reads a JSON number into T, which fixes its range and precision, and
// wraps it as a value.
func numberDecoder[T any](wrap func(T) protoreflect.Value) scalarDecoder {
	return func(raw any) (protoreflect.Value, error) {
		num, ok := raw.(json.Number)
		if !ok {
			return protoreflect.ValueOf(nil), invalidValue("number")
		}

		var out T

		err := json.Unmarshal([]byte(num), &out)
		if err != nil {
			return protoreflect.ValueOf(nil), invalidNumber(err)
		}

		return wrap(out), nil
	}
}

// floatDecoder is numberDecoder that also reads the words NaN, Infinity and -Infinity.
func floatDecoder[T float32 | float64](wrap func(T) protoreflect.Value) scalarDecoder {
	numbers := numberDecoder(wrap)
	words := map[string]float64{
		"NaN": math.NaN(), "Infinity": math.Inf(1), "-Infinity": math.Inf(-1),
	}

	return func(raw any) (protoreflect.Value, error) {
		if text, isText := raw.(string); isText {
			if num, known := words[text]; known {
				return wrap(T(num)), nil
			}
		}

		return numbers(raw)
	}
}

// decodeWideSigned reads a 64-bit signed integer from its decimal string.
func decodeWideSigned(raw any) (protoreflect.Value, error) {
	text, ok := raw.(string)
	if !ok {
		return protoreflect.ValueOf(nil), invalidValue("integer")
	}

	num, err := strconv.ParseInt(text, decimalBase, wideBits)
	if err != nil {
		return protoreflect.ValueOf(nil), invalidNumber(err)
	}

	return protoreflect.ValueOfInt64(num), nil
}

// decodeWideUnsigned reads a 64-bit unsigned integer from its decimal string.
func decodeWideUnsigned(raw any) (protoreflect.Value, error) {
	text, ok := raw.(string)
	if !ok {
		return protoreflect.ValueOf(nil), invalidValue("integer")
	}

	num, err := strconv.ParseUint(text, decimalBase, wideBits)
	if err != nil {
		return protoreflect.ValueOf(nil), invalidNumber(err)
	}

	return protoreflect.ValueOfUint64(num), nil
}

// decodeString reads a string, or the wrapped base64 form of one that is not UTF-8.
func decodeString(raw any) (protoreflect.Value, error) {
	if plain, isString := raw.(string); isString {
		return protoreflect.ValueOfString(plain), nil
	}

	wrapped, isObject := raw.(map[string]any)
	if !isObject {
		return protoreflect.ValueOf(nil), invalidValue("string")
	}

	text, isString := wrapped[bytesMember].(string)
	if !isString {
		return protoreflect.ValueOf(nil), invalidValue("string")
	}

	data, err := base64.StdEncoding.DecodeString(text)
	if err != nil {
		return protoreflect.ValueOf(nil), invalidNumber(err)
	}

	return protoreflect.ValueOfString(string(data)), nil
}

// decodeBytes reads bytes from base64; the result is never nil, so a present empty
// value stays present.
func decodeBytes(raw any) (protoreflect.Value, error) {
	text, ok := raw.(string)
	if !ok {
		return protoreflect.ValueOf(nil), invalidValue("bytes")
	}

	data, err := base64.StdEncoding.DecodeString(text)
	if err != nil {
		return protoreflect.ValueOf(nil), invalidNumber(err)
	}

	return protoreflect.ValueOfBytes(append([]byte{}, data...)), nil
}
