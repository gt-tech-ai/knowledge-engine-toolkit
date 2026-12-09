package stub

import (
	"context"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// PermissionGraph stores nothing, so it grants nothing (fail closed).
type PermissionGraph struct{}

// Apply accepts and drops the tuples.
func (PermissionGraph) Apply(context.Context, []types.Tuple, []types.Tuple) error {
	return nil
}

// Expand returns no groups.
func (PermissionGraph) Expand(
	context.Context,
	types.Principal,
) ([]types.Principal, error) {
	return nil, nil
}

// Check is always false: the stub knows no ACL.
func (PermissionGraph) Check(
	context.Context,
	types.ItemRef,
	[]types.Principal,
) (bool, error) {
	return false, nil
}

// InstallStore holds no installs.
type InstallStore struct{}

// Get is CodeNotFound: the stub holds no install.
func (InstallStore) Get(context.Context, string) (types.Grant, error) {
	return types.Grant{}, apperr.New(
		apperr.CodeNotFound,
		"stub install store holds no install",
	)
}

// List returns no installs.
func (InstallStore) List(context.Context, string) ([]types.Grant, error) {
	return nil, nil
}

// SetStatus is CodeNotFound: the stub holds no install.
func (InstallStore) SetStatus(context.Context, string, types.GrantStatus) error {
	return apperr.New(apperr.CodeNotFound, "stub install store holds no install")
}
