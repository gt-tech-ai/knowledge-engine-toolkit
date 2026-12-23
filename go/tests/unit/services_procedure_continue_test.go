package unit_test

import (
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/services/procedure"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
)

const (
	// keepGoingProc is the procedure the continue-on-error cases run.
	keepGoingProc = "lanes"

	// keepGoingLaneA is the first lane's command, which fails.
	keepGoingLaneA = "lane-a"

	// keepGoingLaneB is the second lane's command, which passes.
	keepGoingLaneB = "lane-b"

	// keepGoingStop is a plain step's command, which fails.
	keepGoingStop = "stop"

	// keepGoingAfter is the command of the step after the plain failing one.
	keepGoingAfter = "after"
)

// keepGoingStep is a step running tool with continue_on_error set to keepGoing.
func keepGoingStep(name, tool string, keepGoing bool) types.ProcStep {
	return fixtures.Build(func(row *types.ProcStep) {
		row.Name = name
		row.Tool = tool
		row.ContinueOnError = keepGoing
	})
}

// keepGoingCase is one TestServicesProcedure_ContinueOnError case.
type keepGoingCase struct {
	// name labels the subtest.
	name string

	// steps are the procedure's steps.
	steps []types.ProcStep

	// wantCalls are the command lines run, in order.
	wantCalls []string

	// wantFail are the names of the failed rows, in order.
	wantFail []string
}

// keepGoingCases returns the TestServicesProcedure_ContinueOnError cases.
func keepGoingCases() []keepGoingCase {
	eachLanes := keepGoingStep("lane {item}", textEcho, true)

	eachLanes.Args = []string{"{item}"}
	eachLanes.Each = "['" + keepGoingLaneA + "', '" + keepGoingLaneB + "']"

	broken := keepGoingStep(keepGoingLaneA, textEcho, true)

	broken.Args = []string{"{missing}"}

	return []keepGoingCase{
		{
			name: "a keep-going failure runs the steps after it",
			steps: []types.ProcStep{
				keepGoingStep(keepGoingLaneA, keepGoingLaneA, true),
				keepGoingStep(keepGoingLaneB, keepGoingLaneB, true),
			},
			wantCalls: []string{keepGoingLaneA, keepGoingLaneB},
			wantFail:  []string{keepGoingLaneA},
		},
		{
			name: "a plain failure still stops the sequence",
			steps: []types.ProcStep{
				keepGoingStep(keepGoingLaneA, keepGoingLaneA, true),
				keepGoingStep(keepGoingStop, keepGoingStop, false),
				keepGoingStep(keepGoingAfter, keepGoingAfter, true),
			},
			wantCalls: []string{keepGoingLaneA, keepGoingStop},
			wantFail:  []string{keepGoingLaneA, keepGoingStop},
		},
		{
			name: "a keep-going each runs every item",
			steps: []types.ProcStep{
				eachLanes,
				keepGoingStep(keepGoingAfter, keepGoingAfter, false),
			},
			wantCalls: []string{
				textEcho + " " + keepGoingLaneA,
				textEcho + " " + keepGoingLaneB,
				keepGoingAfter,
			},
			wantFail: []string{"lane " + keepGoingLaneA},
		},
		{
			name: "a keep-going step that errors is its failed row",
			steps: []types.ProcStep{
				broken,
				keepGoingStep(keepGoingLaneB, keepGoingLaneB, false),
			},
			wantCalls: []string{keepGoingLaneB},
			wantFail:  []string{keepGoingLaneA},
		},
	}
}

// runKeepGoingCase runs one case's procedure and checks its calls and failed rows.
func runKeepGoingCase(t *testing.T, kgCase *keepGoingCase) {
	t.Helper()

	rec := fixtures.BuildRef(func(row *recorder) {
		row.out = map[string]string{
			keepGoingLaneA:                  textBoomFailure,
			keepGoingStop:                   textBoomFailure,
			textEcho + " " + keepGoingLaneA: textBoomFailure,
		}
	})
	eng := procEngine(t, rec, []types.Procedure{
		fixtures.Build(func(row *types.Procedure) {
			row.Name = keepGoingProc
			row.Steps = kgCase.steps
		}),
	}, new(procedure.Deps))

	res, err := eng.Run(t.Context(), keepGoingProc, nil, stdx.Zero[types.RunOptions]())
	require.NoError(t, err)
	assert.Equal(t, kgCase.wantCalls, rec.calls)
	assert.True(t, res.HasFailures(), "the run still fails")

	var failed []string

	for _, row := range res {
		if row.Status == types.StatusFail {
			failed = append(failed, row.Name)
		}
	}

	assert.Equal(t, kgCase.wantFail, failed)
}

// TestServicesProcedure_ContinueOnError tests the keep-going step option.
//
// Why this test is important:
//   - a procedure that runs test lanes one after another must report every lane's
//     failure, not only the first, while the run as a whole still fails; and the option
//     must not soften a step that does not set it, or a failed deploy would run on.
//
// What it tests:
//   - a failing continue_on_error step is a failed row and the steps after it run; the
//     run's results still have failures and Run returns no error; a plain failing step
//     after it still stops the sequence; a continue_on_error each step runs every item
//     past a failed one; a continue_on_error step that errors is its failed row and the
//     run goes on; continue_on_error with advisory is refused at load.
func TestServicesProcedure_ContinueOnError(t *testing.T) {
	t.Parallel()

	for _, kgCase := range keepGoingCases() {
		t.Run(kgCase.name, func(t *testing.T) {
			t.Parallel()

			runKeepGoingCase(t, &kgCase)
		})
	}

	both := keepGoingStep(keepGoingLaneA, textEcho, true)

	both.Advisory = true

	_, err := procedure.NewFromConfig(procedure.Config{Procedures: []types.Procedure{
		fixtures.Build(func(row *types.Procedure) {
			row.Name = keepGoingProc
			row.Steps = []types.ProcStep{both}
		}),
	}}, new(procedure.Deps))
	assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err))
}
