package unit_test

import (
	"testing"

	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tools/errcodes"
)

// errcodesGenerator returns the error-code generator under the shared drift checks.
func errcodesGenerator() taxonomyGenerator {
	return taxonomyGenerator{
		newGenerator: errcodes.New,
		source:       errcodes.SourcePath,
		goPath:       errcodes.GoPath,
		pyPath:       errcodes.PythonPath,
		regenerate:   "go generate ./go/core/apperr/...",
	}
}

// TestErrcodes_CommittedOutputsMatchTaxonomy tests that the committed Go and Python
// error-code files are a fresh render of the taxonomy.
//
// Why this test is important:
//   - the taxonomy is the one source of every code and its HTTP, gRPC, retry and
//     message facts; a hand-edited output, or a taxonomy edit that was not
//     regenerated, would let Go and Python disagree on the wire.
//
// What it tests:
//   - the generator renders exactly the Go and Python outputs, and gen.Check over the
//     repository reports both in sync.
func TestErrcodes_CommittedOutputsMatchTaxonomy(t *testing.T) {
	t.Parallel()

	errcodesGenerator().requireInSync(t)
}

// TestErrcodes_HandEditIsDrift tests that editing a generated output by hand is drift.
//
// Why this test is important:
//   - a code changed in one language's output only is exactly the cross-language
//     mismatch the generator exists to prevent; the drift check must name the file.
//
// What it tests:
//   - a code value edited in the Go output, or a code added to the Python output,
//     makes gen.Check report that one path out of sync.
func TestErrcodes_HandEditIsDrift(t *testing.T) {
	t.Parallel()

	errcodesGenerator().requireHandEditsDrift(t, []handEdit{
		{
			name: "go value", path: errcodes.GoPath,
			from: `CodeNotFound ErrorCode = "NOT_FOUND"`,
			to:   `CodeNotFound ErrorCode = "MISSING"`,
		},
		{
			name: "python code", path: errcodes.PythonPath,
			from: `    NOT_FOUND = "NOT_FOUND"`,
			to:   "    NOT_FOUND = \"NOT_FOUND\"\n    GONE = \"GONE\"",
		},
	})
}

// TestErrcodes_RejectsInvalidTaxonomy tests that a malformed taxonomy fails to render.
//
// Why this test is important:
//   - a typo in a retry class or a gRPC status name would otherwise render a
//     silently wrong classification into both languages.
//
// What it tests:
//   - an unknown retry class, an unknown gRPC status, a duplicate code, an unknown
//     field and a row missing its Go name each fail Render with CodeInvalidInput.
func TestErrcodes_RejectsInvalidTaxonomy(t *testing.T) {
	t.Parallel()

	row := func(fields string) string {
		return "codes:\n  - code: A\n    go: CodeA\n    doc: a\n    http: 500\n" + fields
	}
	cases := map[string]string{
		"retry class": row("    grpc: INTERNAL\n    retry: sometimes\n"),
		"grpc status": row("    grpc: TEAPOT\n    retry: none\n"),
		"duplicate": row("    grpc: INTERNAL\n    retry: none\n") +
			"  - {code: A, go: CodeB, doc: b, http: 500, grpc: INTERNAL, retry: none}\n",
		textUnknownField: row("    grpc: INTERNAL\n    retry: none\n    colour: red\n"),
		"missing go": "codes:\n  - {code: A, doc: a, http: 500, grpc: INTERNAL," +
			" retry: none}\n",
	}

	for name, src := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			cb := memoryCodebase(t, map[string]string{errcodes.SourcePath: src})

			_, err := errcodes.New().Render(t.Context(), cb)

			require.Error(t, err)
			require.True(t, apperr.Is(err, apperr.CodeInvalidInput), err.Error())
		})
	}
}

// TestErrcodes_RendersLogLevelColumn tests that the optional log_level column reaches
// both rendered outputs and that an unknown level is rejected.
//
// Why this test is important:
//   - whether a code logs a stack, and at what level its refusal logs, is a fact of the
//     code; a level the generator silently dropped or mistyped would make Go and
//     Python log the same refusal at different levels.
//
// What it tests:
//   - a row with log_level info renders a level into the Go codeInfo and a LOG_LEVEL
//     entry into the Python module;
//   - a row with an unknown level, or one spelling out the default (error), fails
//     Render with CodeInvalidInput naming log_level.
func TestErrcodes_RendersLogLevelColumn(t *testing.T) {
	t.Parallel()

	row := func(level string) string {
		return "codes:\n  - {code: A, go: CodeA, doc: a, http: 400, grpc: INVALID_ARGUMENT," +
			" retry: permanent, log_level: " + level + "}\n"
	}

	out, err := errcodes.New().Render(
		t.Context(),
		memoryCodebase(t, map[string]string{errcodes.SourcePath: row("info")}),
	)

	require.NoError(t, err)
	require.Contains(t, string(out[errcodes.GoPath]), "logLevel: SeverityInfo")
	require.Contains(t, string(out[errcodes.PythonPath]), "ErrorCode.A: 20")

	for _, level := range []string{"loud", "error"} {
		_, err = errcodes.New().Render(
			t.Context(),
			memoryCodebase(t, map[string]string{errcodes.SourcePath: row(level)}),
		)

		require.Error(t, err, level)
		require.True(t, apperr.Is(err, apperr.CodeInvalidInput), err.Error())
		require.Contains(t, err.Error(), "log_level")
	}
}
