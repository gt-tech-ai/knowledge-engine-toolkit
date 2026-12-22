package interfaces

import (
	"context"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// SettingsGraph is the consumer's node graph the settings engine (foundation/settings)
// reads: which nodes apply to a request, the ancestors of a node, and who may act at
// one. Every error it returns reaches the engine's caller with its code unchanged. The
// engine never changes a slice it returns.
type SettingsGraph interface {
	// Applicable returns the nodes that apply to req, per axis name, root first. An
	// axis left out has no nodes; every name must be an axis of the registry.
	Applicable(
		ctx context.Context, req types.SettingsContext,
	) (map[string][]types.SettingsNode, error)

	// Ancestors returns node's ancestors on axis, root first, constraint-only kinds
	// included; the root has none.
	Ancestors(
		ctx context.Context, axis string, node types.SettingsNode,
	) ([]types.SettingsNode, error)

	// Administers reports whether caller administers node; an administrator of an
	// ancestor administers every descendant on that axis.
	Administers(
		ctx context.Context, caller types.SettingsCaller, node types.SettingsNode,
	) (bool, error)

	// Holds reports whether caller holds role at node.
	Holds(
		ctx context.Context, caller types.SettingsCaller, node types.SettingsNode, role string,
	) (bool, error)
}

// SettingsEntries is the read side of the consumer's settings values store. The engine
// never changes a slice it returns.
type SettingsEntries interface {
	// At returns the entries of key at nodes for resource, in any order: resource "*"
	// returns every resource of the key, the bare entry included; any other resource
	// returns that resource's entries alone ("" the bare entry alone).
	At(
		ctx context.Context, nodes []types.SettingsNode, key, resource string,
	) ([]types.SettingsEntry, error)
}
