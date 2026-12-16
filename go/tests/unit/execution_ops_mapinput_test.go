package unit_test

import (
	"context"
	"encoding/json"
	"fmt"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/execution/ops"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
)

// TestExecutionOps_MapInputDefaults tests the input a map operation runs with.
//
// Why this test is important:
//   - an MCP caller sends only the arguments it sets, while a procedure's expressions
//     read every input the command declares; a flag the caller omits must reach the run
//     as its declared default (or its type's zero), never as a missing key.
//
// What it tests:
//   - an omitted flag is its default, else its type's zero (false, "", 0, an empty list,
//     a zero duration); an omitted argument is "" and an omitted rest is an empty list; a
//     sent value is kept, a JSON number reaches an int flag as an int and a duration flag
//     as a time.Duration (so a procedure interpolates it as "1.5s", not nanoseconds), and
//     a JSON list a strings flag as []string; the schema still names every key.
func TestExecutionOps_MapInputDefaults(t *testing.T) {
	t.Parallel()

	var got map[string]any

	builder := ops.MapInput([]types.FlagSpec{
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = "dry-run"
			row.Type = types.FlagBool
		}),
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textProfile
			row.Type = types.FlagString
			row.Default = textBase
		}),
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textSeed
			row.Type = types.FlagInt
		}),
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textOnly
			row.Type = types.FlagStrings
		}),
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textWait
			row.Type = types.FlagDuration
		}),
	}, types.ArgSpec{Names: []string{"customer"}, Rest: "cmd", Min: 0}, func(
		_ context.Context, in map[string]any, _ struct{}, _ interfaces.ExecutionObserver,
	) error {
		got = in

		return nil
	})
	operation := builder(
		fixtures.Build(func(row *types.OperationDescriptor) {
			row.Name = textX
		}),
		struct{}{},
	)
	require.NoError(t, operation.Run(t.Context(), &map[string]any{textSeed: 7}, nil))
	assert.Equal(t, map[string]any{
		"dry_run": false, textProfile: textBase, textSeed: 7, textOnly: []string{},
		textWait: time.Duration(0), "customer": "", "cmd": []string{},
	}, got)
	assert.Contains(t, string(operation.InputSchema()), `"dry_run"`)

	require.NoError(t, operation.Run(t.Context(), &map[string]any{
		textSeed: 7.0, textWait: 1.5e9, textOnly: []any{textA, textB}, textProfile: textX,
	}, nil))
	assert.Equal(t, wantGotDefaults, got[textSeed])
	assert.Equal(t, 1500*time.Millisecond, got[textWait])
	assert.Equal(t, "1.5s", fmt.Sprint(got[textWait]))
	assert.Equal(t, []string{textA, textB}, got[textOnly])
	assert.Equal(t, textX, got[textProfile])
}

// TestExecutionOps_MapInputSecretFlag tests how a map operation's secret flag reaches
// each front-end.
//
// Why this test is important:
//   - A credential passed as a tool argument lands in an agent's transcript, its tool
//     log and the run log; a secret flag must never travel that way, while the CLI, where
//     a human typed it, still takes it.
//   - A map input decodes any JSON object, so before this an undeclared key (a typo, or
//     a secret the schema hides) reached the run unchecked, breaking Decode's
//     "rejects a field the input does not declare" contract.
//
// What it tests:
//   - the input schema omits the secret flag and keeps the others;
//   - Decode rejects the secret key and any other undeclared key (CodeInvalidInput
//     naming the key), and admits the declared ones;
//   - DecodeLocal admits the secret key and still rejects an undeclared one.
func TestExecutionOps_MapInputSecretFlag(t *testing.T) {
	t.Parallel()

	operation := ops.MapInput([]types.FlagSpec{
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textClientID
			row.Type = types.FlagString
		}),
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textClientSecretKebab
			row.Type = types.FlagString
			row.Secret = true
		}),
	}, types.ArgSpec{Names: []string{textEnv}, Rest: "", Min: 0}, func(
		context.Context, map[string]any, struct{}, interfaces.ExecutionObserver,
	) error {
		return nil
	})(fixtures.Build(func(row *types.OperationDescriptor) {
		row.Name = "kb"
	}), struct{}{})

	schema := string(operation.InputSchema())
	assert.Contains(t, schema, `"client_id"`)
	assert.NotContains(t, schema, textClientSecret)

	_, err := ops.Decode(operation, []byte(`{"client_id":"a","env":"e"}`))
	require.NoError(t, err)

	for _, raw := range []string{textClientSecretS, `{"bogus":1}`} {
		_, err = ops.Decode(operation, []byte(raw))
		require.Error(t, err, raw)
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), err.Error())
	}

	_, err = ops.Decode(operation, []byte(textClientSecretS))
	assert.Contains(t, err.Error(), textClientSecret)

	in, err := ops.DecodeLocal(operation, []byte(textClientSecretS))
	require.NoError(t, err)
	assert.Equal(t, &map[string]any{textClientSecret: textS}, in)

	_, err = ops.DecodeLocal(operation, []byte(`{"bogus":1}`))
	require.Error(t, err)
}

const (
	// wantGotDefaults is the expected got defaults.
	wantGotDefaults = 7
)

const (
	// textClientSecretS is the literal "{\"client_secret\":\"s\"}".
	textClientSecretS = "{\"client_secret\":\"s\"}"
)

// TestExecutionOps_MapInputDurationSchema tests how a map operation advertises and
// decodes a duration flag.
//
// Why this test is important:
//   - An MCP client fills a tool's arguments from its input schema. A duration flag
//     advertised as an integer reads as a count with no unit: a client that sends 120
//     meaning two minutes gets 120 nanoseconds, and the run refuses or misbehaves. The
//     text form ("2m") is the one a person and an agent both read the same way.
//
// What it tests:
//   - the input schema types a duration flag as a string;
//   - a "2m" argument reaches the run as two minutes.
func TestExecutionOps_MapInputDurationSchema(t *testing.T) {
	t.Parallel()

	var got map[string]any

	builder := ops.MapInput([]types.FlagSpec{
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textWait
			row.Type = types.FlagDuration
		}),
	}, types.ArgSpec{Names: nil, Rest: "", Min: 0}, func(
		_ context.Context, in map[string]any, _ struct{}, _ interfaces.ExecutionObserver,
	) error {
		got = in

		return nil
	})
	operation := builder(
		fixtures.Build(func(row *types.OperationDescriptor) {
			row.Name = textX
		}),
		struct{}{},
	)

	var schema struct {
		Properties map[string]struct {
			Type string `json:"type"`
		} `json:"properties"`
	}

	require.NoError(t, json.Unmarshal(operation.InputSchema(), &schema))
	assert.Equal(t, "string", schema.Properties[textWait].Type)

	require.NoError(t, operation.Run(t.Context(), &map[string]any{textWait: "2m"}, nil))
	assert.Equal(t, 2*time.Minute, got[textWait])
}

// TestExecutionOps_MapInputRefusesALossyNumberBeforeTheRun tests where a map operation
// refuses a fractional number for an int flag.
//
// Why this test is important:
//   - An MCP tool call and a cron job decode their arguments through Decode before a
//     run starts; refusing there means a bad value never starts a background run, and
//     refusing again in Run covers a caller that hands a map straight to the operation
//
// What it tests:
//   - Decode and DecodeLocal refuse {"seed":1.5} with CodeInvalidInput naming the
//     operation and the flag; {"seed":2} decodes and Run hands the run the int 2
//   - Run with {"seed":1.5} returns CodeInvalidInput and never calls the run function
func TestExecutionOps_MapInputRefusesALossyNumberBeforeTheRun(t *testing.T) {
	t.Parallel()

	var (
		calls int
		got   any
	)

	operation := ops.MapInput([]types.FlagSpec{
		fixtures.Build(func(row *types.FlagSpec) {
			row.Name = textSeed
			row.Type = types.FlagInt
		}),
	}, types.ArgSpec{Names: nil, Rest: "", Min: 0}, func(
		_ context.Context, in map[string]any, _ struct{}, _ interfaces.ExecutionObserver,
	) error {
		calls++

		got = in[textSeed]

		return nil
	})(fixtures.Build(func(row *types.OperationDescriptor) {
		row.Name = textX
	}), struct{}{})

	for _, decode := range []func(interfaces.Operation, []byte) (any, error){
		ops.Decode, ops.DecodeLocal,
	} {
		_, err := decode(operation, []byte(`{"seed":1.5}`))
		require.Error(t, err)
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), err.Error())
		assert.Contains(t, err.Error(), `"x"`)
		assert.Contains(t, err.Error(), textSeed)
	}

	in, err := ops.Decode(operation, []byte(`{"seed":2}`))
	require.NoError(t, err)
	require.NoError(t, operation.Run(t.Context(), in, nil))
	assert.Equal(t, lossyWholeInt, got)

	err = operation.Run(t.Context(), &map[string]any{textSeed: lossyHalf}, nil)
	require.Error(t, err)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), err.Error())
	assert.Equal(t, 1, calls)
}
