package interfaces

import (
	"context"

	"github.com/google/uuid"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// DocumentImporter moves one document of one kind from where it lives onto its new
// store. It runs under the document's tenant on ctx and inside the caller's
// transaction; an import workflow holds one per kind.
type DocumentImporter interface {
	// Import moves the document with id and reports what it did: ImportAlreadyDone when
	// it was already moved or has nothing to move, ImportSkippedDocument when it cannot
	// be moved and the importer recorded that. A failure writes nothing.
	Import(ctx context.Context, id uuid.UUID) (types.ImportOutcome, error)
}

// DocumentBacklog lists, across every tenant, the documents no import has reached yet.
// The import has no tenant until it picks a document, so a backlog over a tenant-scoped
// database reads through a privileged lister (a SECURITY DEFINER function, say) that
// returns ids and tenants only and never writes.
type DocumentBacklog interface {
	// ListToImport returns up to limit documents of kind that no import has reached,
	// oldest first.
	ListToImport(ctx context.Context, kind string, limit int) ([]types.DocumentRef, error)

	// CountToImport returns how many documents of kind no import has reached.
	CountToImport(ctx context.Context, kind string) (int, error)
}

// DocumentImportWorkflow is one document import pass, as its scheduler sees it. The
// workflows/docimport Workflow implements it.
type DocumentImportWorkflow interface {
	// Pass imports up to the configured batch of documents of each kind, each under its
	// tenant in its own transaction, and reports what it did.
	Pass(ctx context.Context) (types.DocumentImportPass, error)

	// ImportOne imports one document under ref's tenant, whatever tenant ctx carries,
	// in its own transaction, the step a pass takes for each document it lists. A ref
	// with no tenant is refused.
	ImportOne(ctx context.Context, ref types.DocumentRef) (types.ImportOutcome, error)
}
