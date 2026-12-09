package interfaces

import (
	"context"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// TokenSource turns a grant into an access token: the one interface every grant mode
// (types.GrantMode) is served through. Modes with a refresh token refresh only through
// the grant's single refresher, which owns the install store; the others mint on
// demand. Callers cache a token until shortly before its expiry.
type TokenSource interface {
	// Token returns an access token for grant and its expiry. A grant that is revoked or
	// whose refresh the provider rejected is CodeUnauthorized (permanent: no caller
	// retries it); an unknown install is CodeNotFound; a mode the source does not serve
	// is CodeInvalidInput; an unreachable provider or store is CodeUnavailable or
	// CodeTimeout (transient).
	Token(ctx context.Context, grant types.Grant) (types.Token, error)
}

// Directory reads a provider's principals — users, groups and memberships, nested
// groups included — through its own change cursor. It is what makes permission
// mirroring possible: the consumer maps the principals to platform users and writes the
// memberships to a PermissionGraph.
type Directory interface {
	// Principals returns one page of directory changes starting at cursor (empty = a
	// full read from the start), with the cursor to resume from (types.ChangePage
	// semantics). A non-positive limit lets the backend apply its default page size. An
	// expired cursor is CodeFailedPrecondition (restart from an empty cursor); a
	// rejected grant is CodeUnauthorized; a throttled or unreachable provider is
	// CodeUnavailable (transient).
	Principals(
		ctx context.Context,
		cursor types.Cursor,
		limit int,
	) (types.DirectoryPage, error)
}

// Sink pushes an action out to a provider: post a message, create a ticket, update a
// record. A sink is thin: it holds an install's grant and calls the provider.
type Sink interface {
	// Deliver performs action once and reports the provider's id for what it created
	// or changed. An action the provider refuses (an unknown target, invalid fields) is
	// CodeInvalidInput; a rejected grant is CodeUnauthorized; a throttled or unreachable
	// provider is CodeUnavailable (transient: the caller decides whether a retry could
	// deliver twice).
	Deliver(ctx context.Context, action types.Action) (types.Delivery, error)
}

// Seeder writes a fixture corpus into a provider sandbox namespace, so a provider is
// tested against its real API. Only dev tools and tests use it, with a separate admin
// grant; a production connector never does.
type Seeder interface {
	// Seed renders set into namespace (a site, folder, space, channel prefix or record
	// tag), creating what is missing and updating what differs. An empty namespace is
	// CodeInvalidInput; a rejected grant is CodeUnauthorized; a throttled or
	// unreachable provider is CodeUnavailable.
	Seed(ctx context.Context, namespace string, set types.FixtureSet) error

	// Reset removes everything Seed wrote into namespace and nothing outside it. An
	// empty namespace is CodeInvalidInput; errors otherwise as Seed.
	Reset(ctx context.Context, namespace string) error
}

// InstallStore holds an org's provider grants (installs). Its reads never return
// secret material: a Grant it returns has AWS and App nil, and a TokenSource resolves
// the sealed material by the grant's InstallID.
type InstallStore interface {
	// Get returns the install whose Grant.ID is id, with InstallID set for a non-inline
	// mode. An unknown id is CodeNotFound; an unreachable store is CodeUnavailable.
	Get(ctx context.Context, id string) (types.Grant, error)

	// List returns org's installs, none when it has none. An unreachable store is
	// CodeUnavailable.
	List(ctx context.Context, org string) ([]types.Grant, error)

	// SetStatus moves the install with id to status (a revoke, or an error after a
	// rejected refresh). An unknown id is CodeNotFound; an unreachable store is
	// CodeUnavailable.
	SetStatus(ctx context.Context, id string, status types.GrantStatus) error
}
