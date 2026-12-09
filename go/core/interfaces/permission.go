package interfaces

import (
	"context"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// PermissionGraph stores who may see which item, mirrored from the sources: item ACL
// tuples and group memberships, in provider principals. Effective access is the
// source's ACL AND the platform's own policy; the graph answers only the source half,
// and it fails closed: anything it does not know grants nothing.
type PermissionGraph interface {
	// Apply adds the add tuples and removes the remove tuples in one step, so a
	// permission change re-stamps an item without a window where it has both or neither
	// ACL. Removing a tuple that is absent is not an error. An unreachable store is
	// CodeUnavailable.
	Apply(ctx context.Context, add, remove []types.Tuple) error

	// Expand returns every group principal is a member of, transitively (nested groups
	// included), not principal itself; none when it belongs to no group. An unreachable
	// store is CodeUnavailable.
	Expand(ctx context.Context, principal types.Principal) ([]types.Principal, error)

	// Check reports whether any of principals, or a group one of them expands to, may
	// see the item ref; false for an item the graph holds no ACL for. An unreachable
	// store is CodeUnavailable, never true.
	Check(
		ctx context.Context,
		ref types.ItemRef,
		principals []types.Principal,
	) (bool, error)
}
