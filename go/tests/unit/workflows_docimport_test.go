package unit_test

import (
	"context"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/tenant"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/workflows/docimport"
)

const (
	// dimName is the decorated name the tests give the workflow.
	dimName = "document_import"
	// dimNotes and dimSheets are the two document kinds the tests import.
	dimNotes  = "notes"
	dimSheets = "sheets"
	// dimBatch is the default batch: the limit every pass lists with.
	dimBatch = 20
	// dimInterval is the default interval between passes.
	dimInterval = 10 * time.Minute
	// dimPassDone and dimSkipped are the workflow's two log lines.
	dimPassDone = "document import: pass done"
	dimSkipped  = "document import: document skipped"
	// dimFourTx is how many transactions the first test opens: one per document.
	dimFourTx = 4
	// dimTwoTx is how many transactions the combined-error test opens.
	dimTwoTx = 2
	// dimThreeErrs is how many failures the combined-error test collects.
	dimThreeErrs = 3
)

// dimFlow builds the import workflow over backlog and importers, running each document
// in a transaction on txm and logging to logger, with the default config.
func dimFlow(
	t *testing.T,
	backlog interfaces.DocumentBacklog,
	importers map[string]interfaces.DocumentImporter,
	txm interfaces.TransactionManager,
	logger interfaces.Logger,
) *docimport.Workflow {
	t.Helper()

	flow, err := docimport.New(new(fixtures.Decorations()), dimName, &docimport.Deps{
		Backlog: backlog, Importers: importers, Tx: txm, Logger: logger,
	}, docimport.DefaultConfig())
	require.NoError(t, err)

	return flow
}

// dimRef returns a document of kind with fresh ids.
func dimRef(kind string) types.DocumentRef {
	return types.DocumentRef{ID: uuid.New(), OrgID: uuid.New(), Kind: kind}
}

// dimImportsUnder is an Import that requires the tenant on its context to be org and
// returns outcome.
func dimImportsUnder(
	t *testing.T,
	org uuid.UUID,
	outcome types.ImportOutcome,
) func(context.Context, uuid.UUID) (types.ImportOutcome, error) {
	t.Helper()

	return func(ctx context.Context, _ uuid.UUID) (types.ImportOutcome, error) {
		got, ok := tenant.FromContext(ctx)
		require.True(t, ok)
		require.Equal(t, org, got)
		require.True(t, interfaces.InTx(ctx), "each document runs in a transaction")

		return outcome, nil
	}
}

// TestDocimport_PassImportsEachDocumentUnderItsOwnTenant tests one import pass.
//
// Why this test is important:
//   - The pass has no tenant until it picks a document; importing one under another's
//     tenant would write one tenant's history into another's, one failing document must
//     not stop the rest from moving, and each kind must reach its own importer.
//
// What it tests:
//   - Each listed document is imported by its kind's importer under its own tenant in
//     its own transaction; a failure on one is returned after the others were tried;
//     the pass counts imported, skipped and remaining across both kinds.
func TestDocimport_PassImportsEachDocumentUnderItsOwnTenant(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	backlog := mocks.NewMockDocumentBacklog(ctrl)
	notes, sheets := mocks.NewMockDocumentImporter(
		ctrl,
	), mocks.NewMockDocumentImporter(
		ctrl,
	)
	flow := dimFlow(t, backlog, map[string]interfaces.DocumentImporter{
		dimNotes: notes, dimSheets: sheets,
	}, txManager(t, dimFourTx, nil), fixtures.NopLogger())

	imported, skipped, failing := dimRef(dimNotes), dimRef(dimNotes), dimRef(dimNotes)
	sheet := dimRef(dimSheets)

	backlog.EXPECT().ListToImport(gomock.Any(), dimNotes, dimBatch).
		Return([]types.DocumentRef{imported, skipped, failing}, nil)
	backlog.EXPECT().CountToImport(gomock.Any(), dimNotes).Return(1, nil)
	backlog.EXPECT().ListToImport(gomock.Any(), dimSheets, dimBatch).
		Return([]types.DocumentRef{sheet}, nil)
	backlog.EXPECT().CountToImport(gomock.Any(), dimSheets).Return(0, nil)

	notes.EXPECT().Import(gomock.Any(), imported.ID).
		DoAndReturn(dimImportsUnder(t, imported.OrgID, types.ImportedDocument))
	notes.EXPECT().Import(gomock.Any(), skipped.ID).
		DoAndReturn(dimImportsUnder(t, skipped.OrgID, types.ImportSkippedDocument))
	notes.EXPECT().Import(gomock.Any(), failing.ID).
		Return(types.ImportAlreadyDone, apperr.New(apperr.CodeUnavailable, "db down"))
	sheets.EXPECT().Import(gomock.Any(), sheet.ID).
		DoAndReturn(dimImportsUnder(t, sheet.OrgID, types.ImportedDocument))

	pass, err := flow.Pass(t.Context())
	require.Error(t, err)
	assert.Equal(t, apperr.CodeUnavailable, apperr.Code(err))
	assert.Equal(t, types.DocumentImportPass{Imported: 2, Skipped: 1, Remaining: 1}, pass)
}

// TestDocimport_RefusesAKindWithNoImporter tests ImportOne for an unknown kind.
//
// Why this test is important:
//   - A backlog row of a kind nobody imports must fail loudly rather than be counted as
//     moved, or the document would never reach its new store.
//
// What it tests:
//   - ImportOne of a kind with no importer is CodeInvalidInput with no outcome and
//     opens no transaction (the transaction manager mock expects none).
func TestDocimport_RefusesAKindWithNoImporter(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	flow := dimFlow(t, mocks.NewMockDocumentBacklog(ctrl),
		map[string]interfaces.DocumentImporter{}, mocks.NewMockTransactionManager(ctrl),
		fixtures.NopLogger())

	outcome, err := flow.ImportOne(t.Context(), dimRef(dimSheets))
	assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err))
	assert.Empty(t, outcome)
}

// TestDocimport_ImportOneRunsUnderTheRefsTenant tests ImportOne's tenant.
//
// Why this test is important:
//   - ImportOne is public: a caller that re-imports one document from a request whose
//     context carries another tenant must still import it under the document's own
//     tenant, or one tenant's document would be written into another's scope; and a
//     backlog row with no tenant must never open a transaction owned by nobody.
//
// What it tests:
//   - Called on a context carrying another tenant, the importer runs under the ref's
//     OrgID, in a transaction.
//   - A ref with the nil OrgID is CodeInvalidInput with no outcome and opens no
//     transaction (the transaction manager mock expects exactly the first).
func TestDocimport_ImportOneRunsUnderTheRefsTenant(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	notes := mocks.NewMockDocumentImporter(ctrl)
	flow := dimFlow(t, mocks.NewMockDocumentBacklog(ctrl),
		map[string]interfaces.DocumentImporter{dimNotes: notes}, txManager(t, 1, nil),
		fixtures.NopLogger())
	ref := dimRef(dimNotes)

	notes.EXPECT().Import(gomock.Any(), ref.ID).
		DoAndReturn(dimImportsUnder(t, ref.OrgID, types.ImportedDocument))

	outcome, err := flow.ImportOne(tenant.WithTenant(t.Context(), uuid.New()), ref)
	require.NoError(t, err)
	assert.Equal(t, types.ImportedDocument, outcome)

	orphan := types.DocumentRef{ID: uuid.New(), OrgID: uuid.Nil, Kind: dimNotes}

	outcome, err = flow.ImportOne(t.Context(), orphan)
	assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err))
	assert.Empty(t, outcome)
}

// TestDocimport_OneFailureDoesNotStopTheRest tests that failures are collected.
//
// Why this test is important:
//   - One poison document, one unreachable backlog count or one kind whose listing
//     fails must never hold back the documents behind it; each failure is reported, but
//     only after everything else was tried.
//
// What it tests:
//   - The first document's import fails and the second is still imported; the count
//     after it fails; the other kind's listing fails. The pass reports the one import,
//     and its error combines all three failures, each with its own code.
func TestDocimport_OneFailureDoesNotStopTheRest(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	backlog := mocks.NewMockDocumentBacklog(ctrl)
	notes := mocks.NewMockDocumentImporter(ctrl)
	flow := dimFlow(t, backlog, map[string]interfaces.DocumentImporter{
		dimNotes: notes, dimSheets: mocks.NewMockDocumentImporter(ctrl),
	}, txManager(t, dimTwoTx, nil), fixtures.NopLogger())
	first, second := dimRef(dimNotes), dimRef(dimNotes)

	backlog.EXPECT().ListToImport(gomock.Any(), dimNotes, dimBatch).
		Return([]types.DocumentRef{first, second}, nil)
	backlog.EXPECT().CountToImport(gomock.Any(), dimNotes).
		Return(0, apperr.New(apperr.CodeTimeout, "count timed out"))
	backlog.EXPECT().ListToImport(gomock.Any(), dimSheets, dimBatch).
		Return(nil, apperr.New(apperr.CodeInternal, "list failed"))

	gomock.InOrder(
		notes.EXPECT().Import(gomock.Any(), first.ID).
			Return(types.ImportAlreadyDone, apperr.New(apperr.CodeUnavailable, "down")),
		notes.EXPECT().Import(gomock.Any(), second.ID).
			DoAndReturn(dimImportsUnder(t, second.OrgID, types.ImportedDocument)),
	)

	pass, err := flow.Pass(t.Context())
	assert.Equal(t, 1, pass.Imported)

	codes := make([]apperr.ErrorCode, 0, dimThreeErrs)
	for _, each := range apperr.Errors(err) {
		codes = append(codes, apperr.Code(each))
	}

	assert.ElementsMatch(t, []apperr.ErrorCode{
		apperr.CodeUnavailable, apperr.CodeTimeout, apperr.CodeInternal,
	}, codes)
}

// TestDocimport_CountsSkippedAndLogsThem tests the pass's log lines.
//
// Why this test is important:
//   - An operator learns that a document was refused, and how far the backlog has to
//     go, only from these two lines; a runbook reads their exact messages and keys.
//
// What it tests:
//   - A skipped document is counted and logged at Warn as dimSkipped with its code,
//     kind, tenant and id; the pass logs one dimPassDone line with the counts.
func TestDocimport_CountsSkippedAndLogsThem(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	backlog := mocks.NewMockDocumentBacklog(ctrl)
	notes := mocks.NewMockDocumentImporter(ctrl)
	logger := mocks.NewMockLogger(ctrl)
	flow := dimFlow(t, backlog, map[string]interfaces.DocumentImporter{dimNotes: notes},
		txManager(t, 1, nil), logger)
	refused := dimRef(dimNotes)

	backlog.EXPECT().ListToImport(gomock.Any(), dimNotes, dimBatch).
		Return([]types.DocumentRef{refused}, nil)
	backlog.EXPECT().CountToImport(gomock.Any(), dimNotes).Return(0, nil)
	notes.EXPECT().
		Import(gomock.Any(), refused.ID).
		Return(types.ImportSkippedDocument, nil)
	logger.EXPECT().WithContext(gomock.Any()).Return(logger).AnyTimes()
	logger.EXPECT().Warn(dimSkipped, "code", string(apperr.CodeInvalidInput),
		"kind", dimNotes, "org_id", refused.OrgID, "document_id", refused.ID)
	logger.EXPECT().Info(dimPassDone, "imported", 0, "skipped", 1, "remaining", 0)

	pass, err := flow.Pass(t.Context())
	require.NoError(t, err)
	assert.Equal(t, types.DocumentImportPass{Imported: 0, Skipped: 1, Remaining: 0}, pass)
}

// TestDocimport_ConfigDefaultsAndValidate tests Config and New's refusals.
//
// Why this test is important:
//   - A zero interval would spin the scheduler and a zero batch would import nothing
//     forever; both must fail at boot, and the defaults must stay the values existing
//     configuration relies on.
//
// What it tests:
//   - DefaultConfig is every 10 minutes, 20 documents, and validates.
//   - A non-positive interval or batch is CodeInvalidInput, from Validate and from New.
//   - New with an empty name is CodeInvalidInput.
func TestDocimport_ConfigDefaultsAndValidate(t *testing.T) {
	t.Parallel()

	cfg := docimport.DefaultConfig()
	assert.Equal(t, docimport.Config{Interval: dimInterval, Batch: dimBatch}, cfg)
	require.NoError(t, cfg.Validate())

	deps := &docimport.Deps{
		Backlog: nil, Importers: nil, Tx: nil, Logger: fixtures.NopLogger(),
	}

	for _, bad := range []docimport.Config{
		{Interval: 0, Batch: dimBatch},
		{Interval: dimInterval, Batch: 0},
		{Interval: -time.Second, Batch: -1},
	} {
		assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(bad.Validate()), "%+v", bad)

		_, err := docimport.New(new(fixtures.Decorations()), dimName, deps, bad)
		assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err), "%+v", bad)
	}

	_, err := docimport.New(new(fixtures.Decorations()), "", deps, cfg)
	assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err))
}
