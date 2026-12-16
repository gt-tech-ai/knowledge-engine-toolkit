package ops

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"reflect"
	"sync"

	"github.com/invopop/jsonschema"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// Builder builds one operation from its descriptor over the front-end's environment.
type Builder[E any] func(desc types.OperationDescriptor, env E) interfaces.Operation

// funcOp is an operation whose input is a T and whose run is a function.
type funcOp[T, E any] struct {
	// env is the captured environment.
	env E

	// schema returns T's JSON Schema, reflected on first use.
	schema func() []byte

	// run executes the operation.
	run func(ctx context.Context, in *T, env E, obs interfaces.ExecutionObserver) error

	// desc is the operation's descriptor.
	desc types.OperationDescriptor
}

// Func returns the Builder of an operation whose input is a T: front-ends decode into
// a fresh *T, its schema is reflected from T's json tags (a field type may supply its
// own schema with a JSONSchema method), and run receives a copy of the decoded input.
func Func[T, E any](
	run func(ctx context.Context, in *T, env E, obs interfaces.ExecutionObserver) error,
) Builder[E] {
	return func(desc types.OperationDescriptor, env E) interfaces.Operation {
		return &funcOp[T, E]{
			desc: desc, env: env, run: run,
			schema: sync.OnceValue(func() []byte { return ReflectInputSchema(new(T)) }),
		}
	}
}

// Descriptor returns the operation's descriptor.
func (o *funcOp[T, E]) Descriptor() types.OperationDescriptor { return o.desc }

// NewInput returns a fresh *T for a front-end to decode arguments into.
func (*funcOp[T, E]) NewInput() any { return new(T) }

// InputSchema returns T's JSON Schema.
func (o *funcOp[T, E]) InputSchema() []byte { return o.schema() }

// Run executes the operation over a copy of the input; an input that is not a non-nil
// *T is CodeInvalidInput naming the operation.
func (o *funcOp[T, E]) Run(
	ctx context.Context,
	input any,
	obs interfaces.ExecutionObserver,
) error {
	value, ok := input.(*T)
	if !ok || value == nil {
		var zero T

		return apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
			"operation %q: input is %T, want *%T", o.desc.Name, input, zero,
		))
	}

	cp := *value

	return o.run(ctx, &cp, o.env, obs)
}

// seededOp seeds the defaults an omitted argument takes into every fresh input.
type seededOp[T any] struct {
	interfaces.Operation

	// seed sets the input's defaults.
	seed func(in *T)
}

// WithDefaults wraps b so every input it hands out starts from seed's defaults, which a
// front-end's decode leaves unless the caller sets them.
func WithDefaults[T, E any](b Builder[E], seed func(in *T)) Builder[E] {
	return func(desc types.OperationDescriptor, env E) interfaces.Operation {
		return seededOp[T]{Operation: b(desc, env), seed: seed}
	}
}

// NewInput returns the wrapped operation's fresh *T with the defaults seeded.
func (o seededOp[T]) NewInput() any {
	in := o.Operation.NewInput()
	if t, ok := in.(*T); ok {
		o.seed(t)
	}

	return in
}

// check reports a nil seed, or a seed for another input type than the wrapped
// operation's, which would otherwise panic or never apply, here or in a seeded
// operation this one wraps.
func (o seededOp[T]) check() error {
	if o.seed == nil {
		return apperr.New(
			apperr.CodeInvalidInput,
			fmt.Sprintf("nil defaults seed for %T", new(T)),
		)
	}

	in := o.Operation.NewInput()
	if _, ok := in.(*T); !ok {
		return apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
			"defaults seed %T, but the operation's input is %T", new(T), in,
		))
	}

	if inner, ok := o.Operation.(interface{ check() error }); ok {
		return inner.check()
	}

	return nil
}

// ReflectInputSchema reflects v's json-tagged fields into an inlined, closed schema
// with no $schema version (an MCP tool requires a top-level "type": "object"). Input
// types are static structs, so a marshal failure is a programming error and panics.
func ReflectInputSchema(value any) []byte {
	var reflector jsonschema.Reflector

	reflector.DoNotReference = true
	reflector.ExpandedStruct = true

	r := &reflector
	s := r.Reflect(value)

	s.Version = ""

	blob, err := json.Marshal(s)
	if err != nil {
		panic(fmt.Sprintf("ops: reflect schema of %s: %v", reflect.TypeOf(value), err))
	}

	return blob
}

// Decode decodes raw JSON arguments into op's fresh input, rejecting a field the input
// does not declare — for a map input, a key its schema does not name, so a secret flag
// (types.FlagSpec.Secret) is refused too; empty or null raw leaves the input's defaults.
// A bad argument is CodeInvalidInput naming the operation, and so is a number a map
// input's int or duration flag cannot hold exactly (a fraction, a non-finite value or
// one outside the int range), refused here so the operation never starts. It is the
// decode for a caller that is not a human at the terminal (an MCP tool call, a CronJob's
// arguments).
func Decode(op interfaces.Operation, raw []byte) (any, error) {
	return decodeInput(op, raw, publicFlags)
}

// DecodeLocal is Decode for a front-end where a human typed the arguments (the CLI): it
// also admits the operation's secret flags, and refuses a lossy number the same way.
func DecodeLocal(op interfaces.Operation, raw []byte) (any, error) {
	return decodeInput(op, raw, allFlags)
}

// inputChecker is an input an operation checks itself (a map input): undeclared returns
// the first key in that neither its flags (their secret ones only when local) nor its
// arguments declare, or "" when every key is declared; invalid returns the first sent
// flag value its flag's type cannot hold exactly (a fractional or out-of-range number
// for an int or duration flag) as CodeInvalidInput, or nil.
type inputChecker interface {
	undeclared(in map[string]any, access flagAccess) string
	invalid(in map[string]any) error
}

// decodeInput is Decode, admitting a map input's secret flags when local.
func decodeInput(
	operation interfaces.Operation,
	raw []byte,
	access flagAccess,
) (any, error) {
	input := operation.NewInput()
	trimmed := bytes.TrimSpace(raw)

	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return input, nil
	}

	name := operation.Descriptor().Name
	dec := json.NewDecoder(bytes.NewReader(trimmed))
	dec.DisallowUnknownFields()

	err := dec.Decode(input)
	if err != nil {
		return nil, apperr.Wrap(err, apperr.CodeInvalidInput, fmt.Sprintf(
			"operation %q: decode arguments", name,
		))
	}

	checker, checks := operation.(inputChecker)
	lookup, isMap := input.(*map[string]any)

	if !checks || !isMap || lookup == nil {
		return input, nil
	}

	if key := checker.undeclared(*lookup, access); key != "" {
		return nil, apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
			"operation %q: unknown argument %q", name, key,
		))
	}

	if err := checker.invalid(*lookup); err != nil {
		return nil, apperr.Wrap(
			err, apperr.CodeInvalidInput, fmt.Sprintf("operation %q", name),
		)
	}

	return input, nil
}
