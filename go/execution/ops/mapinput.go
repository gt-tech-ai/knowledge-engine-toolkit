package ops

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"math"
	"slices"
	"time"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// MapRun runs an operation over its map input.
type MapRun[E any] func(
	ctx context.Context,
	in map[string]any,
	env E,
	obs interfaces.ExecutionObserver,
) error

// JSON Schema keywords and types the map schema uses.
const (
	schemaType   = "type"
	schemaString = "string"
)

// mapOp is an operation whose input is a map shaped by flag specs.
type mapOp[E any] struct {
	// env is the captured environment.
	env E

	// run executes the operation.
	run MapRun[E]

	// desc is the operation's descriptor.
	desc types.OperationDescriptor

	// schema is the input's JSON Schema.
	schema []byte

	// flags shape the input; an omitted flag runs as its default.
	flags []types.FlagSpec

	// args are the input's arguments; an omitted one runs as "" (the rest as no items).
	args types.ArgSpec
}

// MapInput returns the Builder of an operation whose input is a map[string]any keyed by
// the flags' fields and the arguments' names, so a command defined as data (a
// CommandSpec) needs no Go input type; its schema is derived from the same specs, so the
// MCP tool of the operation takes exactly the command's flags.
func MapInput[E any](
	flags []types.FlagSpec,
	args types.ArgSpec,
	run MapRun[E],
) Builder[E] {
	schema := MapSchema(flags, args)

	return func(desc types.OperationDescriptor, env E) interfaces.Operation {
		return &mapOp[E]{
			desc: desc, env: env, run: run, schema: schema, flags: flags, args: args,
		}
	}
}

// Descriptor returns the operation's descriptor.
func (o *mapOp[E]) Descriptor() types.OperationDescriptor { return o.desc }

// NewInput returns a fresh empty input.
func (*mapOp[E]) NewInput() any { return &map[string]any{} }

// InputSchema returns the schema derived from the flags.
func (o *mapOp[E]) InputSchema() []byte { return o.schema }

// flagAccess says which of an operation's flags a caller may set.
type flagAccess int

const (
	// publicFlags admits every flag except the secret ones (a remote caller).
	publicFlags flagAccess = iota
	// allFlags admits the secret flags too (a local caller).
	allFlags
)

// undeclared returns the first key of in, in sorted order, that no argument and no flag
// declares — a secret flag counting only when local — or "".
func (o *mapOp[E]) undeclared(in map[string]any, access flagAccess) string {
	for _, k := range slices.Sorted(maps.Keys(in)) {
		if !o.declares(k, access) {
			return k
		}
	}

	return ""
}

// declares reports whether key names one of the op's arguments, or a flag (a secret one
// only when local).
func (o *mapOp[E]) declares(key string, access flagAccess) bool {
	if key == o.args.Rest && key != "" || slices.Contains(o.args.Names, key) {
		return true
	}

	for i := range o.flags {
		if o.flags[i].FlagField() == key {
			return access == allFlags || !o.flags[i].Secret
		}
	}

	return false
}

// invalid returns the first sent, declared flag of in, in declared order, whose value
// its flag's type cannot hold exactly (a fractional or out-of-range number for an int or
// duration flag), as CodeInvalidInput naming the flag; nil when every value fits. It
// does not change in.
func (o *mapOp[E]) invalid(in map[string]any) error {
	for idx := range o.flags {
		value, sent := in[o.flags[idx].FlagField()]
		if !sent {
			continue
		}

		_, err := coerce(&o.flags[idx], value)
		if err != nil {
			return err
		}
	}

	return nil
}

// Run executes the operation; an input that is not a *map[string]any, or one with a
// number its flag cannot hold exactly, is CodeInvalidInput and the operation does not
// run.
func (o *mapOp[E]) Run(
	ctx context.Context,
	input any,
	obs interfaces.ExecutionObserver,
) error {
	lookup, ok := input.(*map[string]any)
	if !ok || lookup == nil {
		return apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
			"operation %q: input is %T, want *map[string]any", o.desc.Name, input))
	}

	filled := make(map[string]any, len(*lookup))
	maps.Copy(filled, *lookup)

	err := FillInput(o.flags, o.args, filled)
	if err != nil {
		return apperr.Wrap(
			err, apperr.CodeInvalidInput, fmt.Sprintf("operation %q", o.desc.Name),
		)
	}

	return o.run(ctx, filled, o.env, obs)
}

// FillInput puts every key the caller omitted into in — a flag's default, else its type's
// zero; "" for an argument and no items for the rest — and coerces a sent flag to its
// type (JSON decodes every number as a float64, every list as []any), so a run reads
// every input the command declares, typed the same whichever front-end sent it. A
// composite that runs an operation's procedure directly, outside its MapInput operation,
// fills the same way so the procedure sees every declared input.
//
// A number an int or duration flag cannot hold exactly (a fraction, a non-finite value,
// or one outside the int range), sent or declared as the flag's default, is
// CodeInvalidInput naming the flag, as the CLI's flag parser refuses it; it is never
// truncated. Flags fill in declared order and the first such error returns, leaving
// lookup partly filled, so a caller discards lookup on error. A JSON integer above 2^53
// is already rounded by the decoder's float64 before FillInput sees it, which no check
// here can detect.
func FillInput(flags []types.FlagSpec, args types.ArgSpec, lookup map[string]any) error {
	for idx := range flags {
		err := fillFlag(&flags[idx], lookup)
		if err != nil {
			return err
		}
	}

	for _, n := range args.Names {
		setIfAbsent(lookup, n, "")
	}

	if args.Rest != "" {
		setIfAbsent(lookup, args.Rest, []string{})
	}

	return nil
}

// fillFlag coerces a supplied flag, or sets its default; a value or default the flag's
// type cannot hold exactly is CodeInvalidInput.
func fillFlag(flagSpec *types.FlagSpec, lookup map[string]any) error {
	value, ok := lookup[flagSpec.FlagField()]
	if !ok {
		def, err := flagDefault(flagSpec)
		if err != nil {
			return err
		}

		lookup[flagSpec.FlagField()] = def

		return nil
	}

	coerced, err := coerce(flagSpec, value)
	if err != nil {
		return err
	}

	lookup[flagSpec.FlagField()] = coerced

	return nil
}

// setIfAbsent sets key only when in has no value for it.
func setIfAbsent(in map[string]any, key string, value any) {
	if _, ok := in[key]; !ok {
		in[key] = value
	}
}

// WholeInt returns value as an int when it holds a whole number the int range can hold
// exactly: an int; an int64 in the int range; or a float64 that is finite, has no
// fraction, and lies in [math.MinInt, math.MaxInt]. Anything else, any other type
// included, is (0, false). A JSON number arrives as a float64, so this is the check that
// keeps a fractional or out-of-range number from being truncated into an int. A JSON
// integer above 2^53 is already rounded by that float64 decode, which WholeInt cannot
// detect.
func WholeInt(value any) (int, bool) {
	switch number := value.(type) {
	case int:
		return number, true
	case int64:
		if int64(int(number)) != number {
			return 0, false
		}

		return int(number), true
	case float64:
		whole, ok := wholeInt64(number)
		if !ok || int64(int(whole)) != whole {
			return 0, false
		}

		return int(whole), true
	default:
		return 0, false
	}
}

// wholeInt64 returns number as an int64 when it is finite, has no fraction and lies in
// [math.MinInt64, math.MaxInt64]. float64(math.MaxInt64) rounds up to 2^63, so the
// upper bound is exclusive.
func wholeInt64(number float64) (int64, bool) {
	if math.IsNaN(number) || math.IsInf(number, 0) || math.Trunc(number) != number ||
		number < math.MinInt64 || number >= -float64(math.MinInt64) {
		return 0, false
	}

	return int64(number), true
}

// coerce converts a JSON-decoded value to the Go type the flag's type binds (int, a
// time.Duration from nanoseconds or its text, []string); any other value is returned as
// sent. A float64 an int or duration flag cannot hold exactly is CodeInvalidInput naming
// the flag, as the CLI's flag parser refuses it; an int or int64 passes unchanged.
func coerce(flagSpec *types.FlagSpec, value any) (any, error) {
	if flagSpec.Type == types.FlagDuration {
		return duration(flagSpec.FlagField(), value)
	}

	switch amount := value.(type) {
	case float64:
		if flagSpec.Type == types.FlagInt {
			return wholeFlag(flagSpec, amount)
		}
	case []any:
		if types.IsListFlag(flagSpec.Type) {
			return stringItems(amount), nil
		}
	default:
		// No other value changes the outcome.
	}

	return value, nil
}

// wholeFlag is amount as an int for an int flag; a fractional, non-finite or
// out-of-range amount is CodeInvalidInput naming the flag.
func wholeFlag(flagSpec *types.FlagSpec, amount float64) (any, error) {
	whole, ok := WholeInt(amount)
	if !ok {
		return nil, apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
			"flag %q: %v is not a whole number in the int range",
			flagSpec.FlagField(), amount,
		))
	}

	return whole, nil
}

// stringItems renders each list item as a string.
func stringItems(items []any) []string {
	out := make([]string, 0, len(items))
	for _, item := range items {
		out = append(out, fmt.Sprint(item))
	}

	return out
}

// flagDefault is flagSpec's declared default, else the zero of its type; a declared
// default its type cannot hold exactly is CodeInvalidInput naming the flag's default.
func flagDefault(flagSpec *types.FlagSpec) (any, error) {
	if flagSpec.Default != nil {
		def, err := coerce(flagSpec, flagSpec.Default)
		if err != nil {
			return nil, apperr.Wrap(err, apperr.CodeInvalidInput,
				fmt.Sprintf("flag %q default", flagSpec.FlagField()))
		}

		return def, nil
	}

	switch flagSpec.Type {
	case types.FlagString:
		return "", nil
	case types.FlagInt:
		return 0, nil
	case types.FlagStrings, types.FlagStringArray:
		return []string{}, nil
	case types.FlagDuration:
		return time.Duration(0), nil
	default:
		return false, nil
	}
}

// duration is v as a time.Duration: a number is nanoseconds, a string its text ("2m");
// any other value, or unparseable text, is returned as sent. A float64 that is not a
// whole number of nanoseconds in the int64 range (time.Duration's) is
// CodeInvalidInput naming field.
func duration(field string, value any) (any, error) {
	switch count := value.(type) {
	case float64:
		nanos, ok := wholeInt64(count)
		if !ok {
			return nil, apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
				"flag %q: %v is not a whole number of nanoseconds", field, count,
			))
		}

		return time.Duration(nanos), nil
	case int64:
		return time.Duration(count), nil
	case int:
		return time.Duration(count), nil
	case string:
		d, err := time.ParseDuration(count)
		if err == nil {
			return d, nil
		}
	default:
		// No other value changes the outcome.
	}

	return value, nil
}

// MapSchema returns the closed object schema of a map input: one property per flag
// (by its field) and per argument, required flags required. A secret flag has no
// property, so a schema-driven caller (an MCP tool) never asks for it.
func MapSchema(flags []types.FlagSpec, args types.ArgSpec) []byte {
	props := map[string]any{}

	required := flagProperties(flags, props)

	required = append(required, argProperties(args, props)...)

	lookup := map[string]any{
		schemaType:             "object",
		"properties":           props,
		"additionalProperties": false,
	}
	if len(required) > 0 {
		lookup["required"] = required
	}

	blob, err := json.Marshal(lookup)
	if err != nil {
		panic(fmt.Sprintf("ops: map schema: %v", err))
	}

	return blob
}

// flagProperties adds each non-secret flag to props and returns the required ones.
func flagProperties(flags []types.FlagSpec, props map[string]any) []string {
	var required []string

	for i := range flags {
		flagSpec := &flags[i]
		if flagSpec.Secret {
			continue
		}

		props[flagSpec.FlagField()] = flagProperty(flagSpec)

		if flagSpec.Required {
			required = append(required, flagSpec.FlagField())
		}
	}

	return required
}

// flagProperty is one flag's JSON schema.
func flagProperty(flagSpec *types.FlagSpec) map[string]any {
	lookup := map[string]any{schemaType: jsonType(flagSpec.Type)}
	if types.IsListFlag(flagSpec.Type) {
		lookup["items"] = map[string]any{schemaType: schemaString}
	}

	if flagSpec.Usage != "" {
		lookup["description"] = flagSpec.Usage
	}

	return lookup
}

// argProperties adds the positional arguments to props and returns the required ones.
func argProperties(args types.ArgSpec, props map[string]any) []string {
	var required []string

	for i, n := range args.Names {
		props[n] = map[string]any{schemaType: schemaString}
		if i < args.Min {
			required = append(required, n)
		}
	}

	if args.Rest != "" {
		props[args.Rest] = map[string]any{
			schemaType: "array",
			"items":    map[string]any{schemaType: schemaString},
		}
	}

	return required
}

// jsonType is the JSON Schema type of a flag type. A duration is a string ("2m"): an
// integer would read as a count with no unit, and the decoder takes a number as
// nanoseconds, so a client sending seconds would get a duration a billion times short.
func jsonType(t string) string {
	switch t {
	case types.FlagString, types.FlagDuration:
		return schemaString
	case types.FlagInt:
		return "integer"
	case types.FlagStrings, types.FlagStringArray:
		return "array"
	default:
		return "boolean"
	}
}
