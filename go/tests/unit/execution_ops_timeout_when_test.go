package unit_test

import (
	"context"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

const (
	// timeoutWhenInput is the boolean input the override keys on.
	timeoutWhenInput = "session"

	// timeoutWhenShort is the descriptor's own bound: short enough that a blocked run
	// trips it.
	timeoutWhenShort = 10 * time.Millisecond

	// timeoutWhenLong is the override's bound.
	timeoutWhenLong = time.Hour
)

// boundedBy returns a run body that reports the deadline it was given: nil when the
// context's deadline is past min away, else it blocks until the context ends.
func boundedBy(minLeft time.Duration) runFunc {
	return func(ctx context.Context, _ any, _ interfaces.ExecutionObserver) error {
		deadline, ok := ctx.Deadline()
		if ok && time.Until(deadline) > minLeft {
			return nil
		}

		<-ctx.Done()

		return ctx.Err()
	}
}

// TestExecutionOpsRegistryRun_TimeoutWhenInputPicksTheBound tests the per-input timeout
// override.
//
// Why this test is important:
//   - One operation can serve a bounded start and a foreground session (a dev stack's
//     "start" vs "start and stream"): a single bound sized for the first kills the
//     second on a healthy run, and a bound sized for the second lets a hung start run
//     for hours.
//
// What it tests:
//   - with the override's input true the run gets the override's bound;
//   - with it false, absent, or a non-map input, the descriptor's own bound applies
//     and a blocked run fails with CodeTimeout naming that bound.
func TestExecutionOpsRegistryRun_TimeoutWhenInputPicksTheBound(t *testing.T) {
	t.Parallel()

	reg := funcRegistryWith(t, timeoutWhenShort,
		[]types.TimeoutOverride{{When: timeoutWhenInput, Timeout: timeoutWhenLong}},
		map[string]runFunc{textSlow: boundedBy(time.Minute)},
	)

	on := map[string]any{timeoutWhenInput: true}
	require.NoError(t, reg.Run(context.Background(), textSlow, &on, nil))

	off := map[string]any{timeoutWhenInput: false}
	for _, input := range []any{&off, &map[string]any{}, nil} {
		err := reg.Run(context.Background(), textSlow, input, nil)
		require.Error(t, err)
		assert.Equal(t, apperr.CodeTimeout, apperr.Code(err))
		assert.Contains(t, err.Error(), "10ms")
	}
}

// TestOperationDescriptorValidate_TimeoutWhen tests the override's validation.
//
// Why this test is important:
//   - Every run stays bounded: an override with no input to key on, a non-positive
//     bound, or a second override for the same input would leave a run's bound
//     unclear or unbounded.
//
// What it tests:
//   - a well-formed override passes;
//   - an empty When, a zero or negative Timeout, and a repeated When are each
//     CodeInvalidInput naming the operation.
func TestOperationDescriptorValidate_TimeoutWhen(t *testing.T) {
	t.Parallel()

	valid := opDesc(textSlow, types.SafetyReadOnly, types.OpLifecycleBounded)

	valid.TimeoutWhen = []types.TimeoutOverride{
		{When: timeoutWhenInput, Timeout: timeoutWhenLong},
	}
	require.NoError(t, valid.Validate())

	for _, when := range [][]types.TimeoutOverride{
		{{When: "", Timeout: timeoutWhenLong}},
		{{When: timeoutWhenInput, Timeout: 0}},
		{{When: timeoutWhenInput, Timeout: -time.Second}},
		{
			{When: timeoutWhenInput, Timeout: timeoutWhenLong},
			{When: timeoutWhenInput, Timeout: timeoutWhenShort},
		},
	} {
		desc := valid

		desc.TimeoutWhen = when

		err := desc.Validate()
		require.Error(t, err)
		assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err))
		assert.Contains(t, err.Error(), textSlow)
	}
}
