// Package docstore is a versioned document layer over the content-addressed stores in
// core/interfaces (NodeStore and RefStore, built by stores/cas).
//
// A document is encoded by its Kind into a Tree of nodes: immutable JSON bodies, each
// addressed by cas.Sum of the kind's domain and the body's RFC 8785 canonical bytes. A
// node has the shape {kind?, fields?, children?, lists?, keys?}: scalar members inline,
// singular children and ordered lists by hash, and, for a list stored as child nodes,
// the field that keys its elements. Equal subtrees share one node, so editing one
// element re-addresses only the nodes on its path to the root (NewProtoKind and
// ChartSpecKind both emit this shape, and Diff and PathHistory read any kind that does).
//
// A save is a Commit (domain "commit/v1"): the document's root, its parents, an author,
// a message, a caller-supplied time and free-form metadata. Commits name their parents
// by hash, so VerifyChain detects an edit to any ancestor. A commit's address is
// EncodeCommit's hash; History returns commits without it, so recompute it when a
// caller needs to Get an older version.
//
// A scope is an opaque owner string (one per document); the package never parses it.
// Two refs live under every scope: RefDraft, moved by Save by compare-and-swap from the
// parent the editor started from, and RefPublished, moved by Publish only forward to a
// descendant of the commit it names. A kind may declare further named refs (forward
// only) and rollback refs by pattern, moved by MoveRollbackRef to any commit in the
// draft's history, backward included. A kind's ValidateSave sees the published document
// and the request's Facts before Save writes anything; that read goes one node at a
// time, so Save stays safe inside a transaction on a single connection.
//
// Errors carry a code: a lost save, publish or rollback race is CodeConflict with the
// current head in the error details under DetailHead, so the loser can rebase and
// retry; a publish to a commit that is not a descendant, or a rollback to one outside
// the draft's history, is CodeFailedPrecondition; a node whose body does not hash to
// its address is CodeInternal; a missing node is CodeNotFound; a malformed document,
// kind or path is CodeInvalidInput. A ValidateSave refusal keeps its own code.
//
// The package imports core and foundation/cas only (plus foundation/chartspec for
// ChartSpecKind), never stores/: the stores arrive through the constructor.
package docstore

import "github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"

const (
	// RefDraft is the ref Save moves: the latest saved version of a document.
	RefDraft = "draft"

	// RefPublished is the ref Publish moves: the latest released version.
	RefPublished = "published"

	// DetailHead is the error detail key a CodeConflict uses to carry the ref's
	// current head, hex encoded (empty when the ref no longer exists).
	DetailHead = "head"
)

const (
	// commitDomain separates commit hashes from every document node's.
	commitDomain types.Domain = "commit/v1"

	// maxDepth bounds every descent: a document, a diff and a path walk refuse
	// nesting past it as CodeInvalidInput.
	maxDepth = 128

	// defaultPageLimit is the page size when Page.Limit is not positive.
	defaultPageLimit = 50

	// maxPageLimit caps Page.Limit.
	maxPageLimit = 1000

	// fetchConcurrency bounds the concurrent node reads of one Getter call.
	fetchConcurrency = 16
)
