// Package stub holds the zero-I/O default backend of every integration family
// (ARCHITECTURE.md#integration-contracts), so a composition root boots with no provider,
// store or graph. Each stub fails closed: it grants no access, mints no token and
// invents no install. It is shipped production code selected by config, not a test
// double.
package stub

import (
	"context"
	"io"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// Compile-time contract assertions.
var (
	_ interfaces.TokenSource     = TokenSource{}
	_ interfaces.ContentSource   = ContentSource{}
	_ interfaces.Directory       = Directory{}
	_ interfaces.Sink            = Sink{}
	_ interfaces.Seeder          = Seeder{}
	_ interfaces.PermissionGraph = PermissionGraph{}
	_ interfaces.InstallStore    = InstallStore{}
)

// TokenSource holds no grant, so it mints nothing.
type TokenSource struct{}

// Token is CodeNotFound: the stub holds no grant.
func (TokenSource) Token(context.Context, types.Grant) (types.Token, error) {
	return types.Token{}, apperr.New(
		apperr.CodeNotFound,
		"stub token source holds no grant",
	)
}

// ContentSource is a source with no content.
type ContentSource struct{}

// TestConnection reaches nothing: 0 items, no error.
func (ContentSource) TestConnection(context.Context) (int, error) {
	return 0, nil
}

// Changes returns an empty page that stays at cursor with nothing more to read.
func (ContentSource) Changes(
	_ context.Context,
	cursor types.Cursor,
	_ int,
) (types.ChangePage, error) {
	return types.ChangePage{Changes: nil, NextCursor: cursor, HasMore: false}, nil
}

// Fetch is CodeNotFound: the stub holds no item.
func (ContentSource) Fetch(context.Context, types.ItemRef) (io.ReadCloser, error) {
	return nil, apperr.New(apperr.CodeNotFound, "stub content source holds no item")
}

// Permissions is CodeNotFound: the stub holds no item, so none is visible.
func (ContentSource) Permissions(context.Context, types.ItemRef) (types.ACL, error) {
	return types.ACL{}, apperr.New(
		apperr.CodeNotFound,
		"stub content source holds no item",
	)
}

// Directory is a directory with no principals.
type Directory struct{}

// Principals returns an empty page that stays at cursor with nothing more to read.
func (Directory) Principals(
	_ context.Context,
	cursor types.Cursor,
	_ int,
) (types.DirectoryPage, error) {
	return types.DirectoryPage{
		Principals:  nil,
		Memberships: nil,
		Removed:     nil,
		NextCursor:  cursor,
		HasMore:     false,
	}, nil
}

// Sink delivers nothing anywhere.
type Sink struct{}

// Deliver drops action and reports an empty delivery.
func (Sink) Deliver(context.Context, types.Action) (types.Delivery, error) {
	return types.Delivery{Ref: ""}, nil
}

// Seeder writes nothing.
type Seeder struct{}

// Seed does nothing.
func (Seeder) Seed(context.Context, string, types.FixtureSet) error {
	return nil
}

// Reset does nothing.
func (Seeder) Reset(context.Context, string) error {
	return nil
}
