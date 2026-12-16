package unit_test

import (
	"context"
	"testing"

	sdkmcp "github.com/modelcontextprotocol/go-sdk/mcp"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/execution/ops"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/transport/mcp"
)

// mcpDrainOp is the operation the integer-input test calls.
const mcpDrainOp = "drain"

// TestTransportMcpCallTool_RefusesAFractionalIntegerInput tests an MCP tool call that
// sends a fractional number for an integer input.
//
// Why this test is important:
//   - An agent's tool call is the one front-end that sends JSON numbers, and the tool's
//     schema promises an integer; a rate of 1.5 silently becoming 1 is a wrong but
//     valid run nobody notices
//
// What it tests:
//   - {"rate": 1.5} is an error result naming INVALID_INPUT and rate, and the operation
//     never runs
//   - {"rate": 2} runs once, and the run reads the Go int 2
func TestTransportMcpCallTool_RefusesAFractionalIntegerInput(t *testing.T) {
	t.Parallel()

	var (
		ran  int
		rate any
	)

	reg, err := ops.NewFromConfig(ops.Config[opsEnv]{
		Policy: fixtures.Build(func(row *types.ExposurePolicy) {
			row.MaxSafety = types.SafetyReadOnly
			row.Lifecycles = allLifecycles()
		}),
		Descriptors: []types.OperationDescriptor{
			opDesc(mcpDrainOp, types.SafetyReadOnly, types.OpLifecycleBounded),
		},
		Builders: map[string]ops.Builder[opsEnv]{
			mcpDrainOp: ops.MapInput([]types.FlagSpec{
				fixtures.Build(func(row *types.FlagSpec) {
					row.Name = lossyIntField
					row.Type = types.FlagInt
				}),
			}, stdx.Zero[types.ArgSpec](), func(
				_ context.Context,
				input map[string]any,
				_ opsEnv,
				_ interfaces.ExecutionObserver,
			) error {
				ran++

				rate = input[lossyIntField]

				return nil
			}),
		},
		Env: stdx.Zero[opsEnv](),
		Log: nil,
	})
	require.NoError(t, err)

	srv, err := mcp.New(reg, new(mcpOpts(t)))
	require.NoError(t, err)

	clientSession := connectMCP(t, srv)

	res := callDrain(t, clientSession, lossyHalf)
	assert.True(t, res.IsError)

	text := toolText(t, res)
	assert.Contains(t, text, string(apperr.CodeInvalidInput))
	assert.Contains(t, text, lossyIntField)
	assert.Zero(t, ran)

	res = callDrain(t, clientSession, lossyWhole)
	assert.False(t, res.IsError, toolText(t, res))
	assert.Equal(t, 1, ran)
	assert.Equal(t, lossyWholeInt, rate)
}

// callDrain calls the drain tool with value as its integer input.
func callDrain(
	t *testing.T,
	clientSession *sdkmcp.ClientSession,
	value any,
) *sdkmcp.CallToolResult {
	t.Helper()

	res, err := clientSession.CallTool(
		context.Background(),
		fixtures.BuildRef(func(row *sdkmcp.CallToolParams) {
			row.Name = mcpDrainOp
			row.Arguments = map[string]any{lossyIntField: value}
		}),
	)
	require.NoError(t, err)

	return res
}
