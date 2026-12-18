// Package docimport is a generic document import pass: it moves documents, kind by
// kind, from wherever they live onto a new store, one document per transaction under
// the document's own tenant. The consumer supplies the backlog (which documents are
// still to move, across every tenant) and one importer per kind, and runs Pass on a
// schedule, such as a loop.Ticker every Config.Interval
// (ARCHITECTURE.md#document-import-workflowsdocimport).
package docimport

import (
	"context"
	"maps"
	"slices"
	"time"

	"github.com/google/uuid"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/tenant"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/decorate"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/workflows/workflow"
)

// Compile-time check: Workflow is a DocumentImportWorkflow.
var _ interfaces.DocumentImportWorkflow = (*Workflow)(nil)

// Config tunes the import.
type Config struct {
	// Interval is how often a pass runs once a pass imports nothing; the scheduler
	// reads it.
	Interval time.Duration `yaml:"interval" mapstructure:"interval"`

	// Batch is the most documents of one kind a pass imports.
	Batch int `yaml:"batch" mapstructure:"batch"`
}

// DefaultConfig imports up to 20 documents of each kind per pass, every 10 minutes once
// the backlog is drained.
func DefaultConfig() Config {
	return Config{Interval: defaultInterval, Batch: defaultBatch}
}

// Validate reports a non-positive interval or batch as CodeInvalidInput.
func (c Config) Validate() error {
	if c.Interval <= 0 || c.Batch <= 0 {
		return apperr.New(apperr.CodeInvalidInput,
			"document import: interval and batch must be positive")
	}

	return nil
}

// Deps are the workflow's collaborators.
type Deps struct {
	// Backlog lists the documents no import has reached.
	Backlog interfaces.DocumentBacklog

	// Importers moves one document, by kind name; a pass imports each kind in name
	// order.
	Importers map[string]interfaces.DocumentImporter

	// Tx opens each document's transaction.
	Tx interfaces.TransactionManager

	// Logger logs each pass and each skipped document.
	Logger interfaces.Logger
}

// Workflow is one document import pass: for each kind it has an importer for, it lists
// the documents the backlog still offers, across every tenant, and imports each under
// its own tenant in its own transaction, so one document that fails does not hold back
// the rest.
type Workflow struct {
	// Base runs each pass through the workflow tier and opens each document's
	// transaction.
	workflow.Base

	// backlog lists the documents the import has not reached.
	backlog interfaces.DocumentBacklog

	// importers moves one document, by kind name.
	importers map[string]interfaces.DocumentImporter

	// logger logs each pass and each skipped document.
	logger interfaces.Logger

	// cfg sets the batch.
	cfg Config
}

// New builds the workflow over deps, decorated from decs under name (each operation as
// name.pass and name.import_one). An empty name or an invalid cfg is CodeInvalidInput.
// It performs no I/O.
func New(
	decs *decorate.Decorations,
	name string,
	deps *Deps,
	cfg Config,
) (*Workflow, error) {
	if name == "" {
		return nil, apperr.New(apperr.CodeInvalidInput,
			"document import: the workflow needs a name")
	}

	err := cfg.Validate()
	if err != nil {
		return nil, err
	}

	base, err := workflow.NewBase[interfaces.DocumentImportWorkflow](*decs, name, deps.Tx)
	if err != nil {
		return nil, err
	}

	return &Workflow{
		Base: base, backlog: deps.Backlog, importers: deps.Importers,
		logger: deps.Logger, cfg: cfg,
	}, nil
}

// Pass imports up to Batch documents of each kind and returns what it did; every
// failure (a listing, a count, one document) is returned combined, each with its own
// code, after everything else was tried. It logs one line with the imported, skipped
// and remaining counts.
func (w *Workflow) Pass(ctx context.Context) (types.DocumentImportPass, error) {
	return w.Exec(ctx, opPass, w.runPass)
}

// ImportOne imports ref under ref.OrgID's tenant, which it sets on ctx over whatever
// tenant ctx carried, in its own transaction, with the importer for ref.Kind, and logs
// a skipped document. A kind with no importer, or a ref with no tenant (the nil
// OrgID), is CodeInvalidInput with no outcome and opens no transaction.
func (w *Workflow) ImportOne(
	ctx context.Context,
	ref types.DocumentRef,
) (types.ImportOutcome, error) {
	importer, ok := w.importers[ref.Kind]
	if !ok {
		return "", apperr.New(apperr.CodeInvalidInput,
			"document import: no importer for kind "+ref.Kind)
	}

	if ref.OrgID == uuid.Nil {
		return "", apperr.New(apperr.CodeInvalidInput,
			"document import: document "+ref.ID.String()+" has no tenant")
	}

	ctx = tenant.WithTenant(ctx, ref.OrgID)

	outcome, err := w.ExecTx(ctx, opImportOne,
		func(ctx context.Context) (types.ImportOutcome, error) {
			return importer.Import(ctx, ref.ID)
		})
	if err == nil && outcome == types.ImportSkippedDocument {
		w.logger.WithContext(ctx).Warn(msgSkipped,
			keyCode, string(apperr.CodeInvalidInput), keyKind, ref.Kind,
			keyOrgID, ref.OrgID, keyDocumentID, ref.ID)
	}

	return outcome, err
}

// runPass is Pass's body: one batch of each kind, then the count still to import.
func (w *Workflow) runPass(ctx context.Context) (types.DocumentImportPass, error) {
	var (
		pass types.DocumentImportPass
		errs []error
	)

	for _, kind := range slices.Sorted(maps.Keys(w.importers)) {
		done, kindErrs := w.passKind(ctx, kind)

		pass.Imported += done.Imported
		pass.Skipped += done.Skipped
		pass.Remaining += done.Remaining

		errs = append(errs, kindErrs...)
	}

	w.logger.WithContext(ctx).Info(msgPassDone,
		keyImported, pass.Imported, keySkipped, pass.Skipped, keyRemaining, pass.Remaining)

	return pass, apperr.Combine(errs...)
}

// passKind imports one batch of kind's documents, then counts the ones still to import.
func (w *Workflow) passKind(
	ctx context.Context,
	kind string,
) (types.DocumentImportPass, []error) {
	refs, err := w.backlog.ListToImport(ctx, kind, w.cfg.Batch)
	if err != nil {
		return types.DocumentImportPass{Imported: 0, Skipped: 0, Remaining: 0},
			[]error{err}
	}

	pass, errs := w.importAll(ctx, refs)

	pass.Remaining, err = w.backlog.CountToImport(ctx, kind)
	if err != nil {
		errs = append(errs, err)
	}

	return pass, errs
}

// importAll imports each of refs (ImportOne sets each one's tenant), counting the
// outcomes, and returns every failure after the other documents were tried.
func (w *Workflow) importAll(
	ctx context.Context,
	refs []types.DocumentRef,
) (pass types.DocumentImportPass, errs []error) {
	for _, ref := range refs {
		outcome, err := w.ImportOne(ctx, ref)
		if err != nil {
			errs = append(errs, err)
		}

		if outcome == types.ImportedDocument {
			pass.Imported++
		}

		if outcome == types.ImportSkippedDocument {
			pass.Skipped++
		}
	}

	return pass, errs
}
