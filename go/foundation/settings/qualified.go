package settings

import (
	"slices"

	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// axisEntries splits entries per registry axis: each axis gets the entries at its own
// applicable nodes, root first, so a shared root appears on every axis and a lock binds
// only the nodes below it on its own axis.
func (e *Engine) axisEntries(
	spec *types.SettingsSpec, inScope scope, entries []types.SettingsEntry,
) [][]types.SettingsEntry {
	out := make([][]types.SettingsEntry, len(e.reg.axes))

	for axis := range e.reg.axes {
		for _, node := range inScope[axis] {
			if e.reg.settableAt(spec, node.Kind) {
				out[axis] = append(out[axis], entriesAt(entries, node)...)
			}
		}
	}

	return out
}

// entriesAt are the entries set at node, in entry order.
func entriesAt(
	entries []types.SettingsEntry, node types.SettingsNode,
) []types.SettingsEntry {
	var out []types.SettingsEntry

	for at := range entries {
		if entries[at].Node == node {
			out = append(out, entries[at])
		}
	}

	return out
}

// restricts reports whether any node on any axis restricts the key.
func restricts(perAxis [][]types.SettingsEntry) bool {
	for _, entries := range perAxis {
		if len(readRestriction(entries, false).order) > 0 {
			return true
		}
	}

	return false
}

// omission is the entry that stands for a restricting node leaving resource out.
func omission(node types.SettingsNode, resource string) types.SettingsEntry {
	return types.SettingsEntry{
		Value:    nil,
		Node:     node,
		Resource: resource,
		Commit:   "",
		Locked:   false,
	}
}

// resolveQualified resolves one resource of a qualified intersection: it is in when
// every restricting node holds it or a lock (its own, or one above) guarantees it.
// Applied are the restricting nodes with whether each holds it, Binding the ones that
// leave it out, Shadowed the omissions a lock overrides.
func resolveQualified(
	spec *types.SettingsSpec, perAxis [][]types.SettingsEntry, resource string,
) types.SettingsResolved {
	res := newResolved(spec, resource)

	var seen []types.SettingsNode

	for _, entries := range perAxis {
		seen = applyAxis(&res, entries, spec.Lockable, seen)
	}

	res.Value = structpb.NewBoolValue(len(res.Binding) == 0)

	return res
}

// applyAxis records one axis's restricting nodes not seen on an earlier axis, and its
// first lock on the resource when none binds yet; it returns the nodes seen so far.
func applyAxis(
	res *types.SettingsResolved, entries []types.SettingsEntry, lockable bool,
	seen []types.SettingsNode,
) []types.SettingsNode {
	restr := readRestriction(entries, lockable)

	for _, node := range restr.order {
		if !slices.Contains(seen, node) {
			seen = append(seen, node)
			applyQualified(res, restr, entries, node)
		}
	}

	if lock, ok := restr.firstLock(res.Resource); ok && res.LockedBy.IsZero() {
		res.LockedBy = lock.node
		res.Commits = addCommit(res.Commits, entries[lock.index].Commit)
	}

	return seen
}

// applyQualified records one restricting node's part in a resource's resolve.
func applyQualified(
	res *types.SettingsResolved, restr *restriction, entries []types.SettingsEntry,
	node types.SettingsNode,
) {
	index, held := restr.holds[node][res.Resource]
	if held {
		res.Applied = append(
			res.Applied,
			types.SettingsApplied{Entry: entries[index], Holds: true},
		)
		res.Commits = addCommit(res.Commits, entries[index].Commit)

		return
	}

	missing := omission(node, res.Resource)

	res.Applied = append(res.Applied, types.SettingsApplied{Entry: missing, Holds: false})

	if restr.guaranteed(res.Resource, node) {
		res.Shadowed = append(res.Shadowed, missing)

		return
	}

	res.Binding = append(res.Binding, node)
}

// firstLock returns the first lock on resource.
func (r *restriction) firstLock(resource string) (lockAt, bool) {
	locks := r.locks[resource]
	if len(locks) == 0 {
		return lockAt{node: types.SettingsNode{Kind: "", ID: ""}, index: 0}, false
	}

	return locks[0], true
}
