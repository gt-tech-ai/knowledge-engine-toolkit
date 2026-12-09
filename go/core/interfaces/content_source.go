package interfaces

import (
	"context"
	"io"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// ConnectionTester is the role of anything that can probe its source with its
// credentials.
type ConnectionTester interface {
	// TestConnection probes the source with the connector's credentials and returns a
	// bounded count of reachable items (e.g. objects under an S3 bucket/prefix), or a
	// coded error when the source is unreachable or the credentials are rejected.
	TestConnection(ctx context.Context) (int, error)
}

// ContentSource is the integration read seam: it brings a provider's content in as a
// stream of changes behind an opaque cursor, with each item's permissions. It is the
// contract every integration source implements (ConnectorSource's ListPage is its
// predecessor, which the existing kinds keep and connector.AsContentSource presents as a
// ContentSource). It holds no provider type, so it lives in dependency-free core.
type ContentSource interface {
	ConnectionTester

	// Changes returns one page of changes starting at cursor (empty = a full read from
	// the start): upserts with their version and, when the provider gives it, their
	// ACL; deletes; and permission-only changes, in the order the source reports them,
	// with the cursor to resume from (see types.ChangePage for what NextCursor and
	// HasMore mean). A non-positive limit lets the backend apply its default page size.
	// An expired cursor is CodeFailedPrecondition: the caller resets to a full
	// reconcile from an empty cursor. A rejected grant is CodeUnauthorized; a throttled
	// or unreachable provider is CodeUnavailable or CodeTimeout (transient); a
	// misconfigured scope is CodeInvalidInput.
	Changes(ctx context.Context, cursor types.Cursor, limit int) (types.ChangePage, error)

	// Fetch streams the body of the item ref (or its export, for a native document
	// with no file body). The caller closes the body; nothing is staged. An item gone
	// from the source is CodeNotFound; errors otherwise as Changes.
	Fetch(ctx context.Context, ref types.ItemRef) (io.ReadCloser, error)

	// Permissions returns the ACL of the item ref, with inherited permissions resolved,
	// for an upsert whose change carried none. Until it succeeds the item is visible to
	// no one (fail closed). An item gone from the source is CodeNotFound; errors
	// otherwise as Changes.
	Permissions(ctx context.Context, ref types.ItemRef) (types.ACL, error)
}

// Scope is a connector kind's own typed selection config: which buckets, prefixes,
// repositories, sites or channels to read, and the include and exclude rules — never
// the credential, which is the SourceConfig's Grant. Each kind declares its Scope type
// in its own package. The interface is open, not sealed, so provider packages
// (including generated ones) declare theirs outside core; the builder refuses a Scope
// whose ScopeKind is not the config's Kind. A SourceConfig holds its Scope by value
// (s3.Scope{…}, not &s3.Scope{…}); a backend refuses a pointer as a Scope of the wrong
// type.
type Scope interface {
	// ScopeKind names the connector kind the scope configures.
	ScopeKind() ConnectorKind
}
