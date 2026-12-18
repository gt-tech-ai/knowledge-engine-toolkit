package docimport

import "time"

const (
	// defaultInterval is how often a pass runs once the backlog is drained.
	defaultInterval = 10 * time.Minute

	// defaultBatch is the most documents of one kind a pass imports.
	defaultBatch = 20

	// opPass and opImportOne are the contract's operations, as the workflow tier
	// decorates them.
	opPass      = "pass"
	opImportOne = "import_one"

	// msgPassDone is the info line each pass logs.
	msgPassDone = "document import: pass done"

	// msgSkipped is the warn line a skipped document logs.
	msgSkipped = "document import: document skipped"

	// keyImported, keySkipped and keyRemaining are the pass line's count keys.
	keyImported  = "imported"
	keySkipped   = "skipped"
	keyRemaining = "remaining"

	// keyCode, keyKind, keyOrgID and keyDocumentID are the skipped line's keys.
	keyCode       = "code"
	keyKind       = "kind"
	keyOrgID      = "org_id"
	keyDocumentID = "document_id"
)
