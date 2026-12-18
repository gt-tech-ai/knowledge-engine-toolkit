package types

import "github.com/google/uuid"

// DocumentRef names one document an import has yet to reach: its kind, id and tenant.
type DocumentRef struct {
	// Kind is the document's kind, which picks the importer that moves it.
	Kind string

	// ID is the document's id.
	ID uuid.UUID

	// OrgID is the tenant the document belongs to.
	OrgID uuid.UUID
}

// ImportOutcome is what an import of one document did.
type ImportOutcome string

const (
	// ImportedDocument means the document was moved onto its new store.
	ImportedDocument ImportOutcome = "imported"

	// ImportAlreadyDone means the document was already moved (or marked skipped), or
	// had nothing to move, so the import wrote nothing.
	ImportAlreadyDone ImportOutcome = "already_done"

	// ImportSkippedDocument means the document could not be moved and the importer
	// recorded that, so the backlog stops offering it; it stays where it was.
	ImportSkippedDocument ImportOutcome = "skipped"
)

// DocumentImportPass is what one import pass did.
type DocumentImportPass struct {
	// Imported is how many documents the pass moved.
	Imported int

	// Skipped is how many documents the pass refused and marked.
	Skipped int

	// Remaining is how many documents the backlog still offers after the pass.
	Remaining int
}
