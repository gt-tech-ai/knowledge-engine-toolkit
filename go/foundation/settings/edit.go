package settings

import (
	"context"
	"slices"

	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// allowed is the decision of an edit that may proceed.
func allowed() types.SettingsEditDecision {
	return refused(types.SettingsReasonNone, types.SettingsNode{Kind: "", ID: ""}, "")
}

// failed is the decision returned beside an error: never allowed, so a caller that
// reads the decision before the error still refuses the edit.
func failed(err error) (types.SettingsEditDecision, error) {
	return types.SettingsEditDecision{
		By:       types.SettingsNode{Kind: "", ID: ""},
		Resource: "",
		Reason:   types.SettingsReasonNone,
		Allowed:  false,
	}, err
}

// refused is a refusal for reason, caused by node, about resource.
func refused(
	reason types.SettingsEditReason, node types.SettingsNode, resource string,
) types.SettingsEditDecision {
	return types.SettingsEditDecision{
		By:       node,
		Resource: resource,
		Reason:   reason,
		Allowed:  reason == types.SettingsReasonNone,
	}
}

// CanEdit answers whether caller may write value (nil for a clear) to key and resource
// at node. It refuses in a fixed order: KEY_NOT_AT_NODE (the key cannot be set at the
// node's kind), NOT_NODE_ADMIN (the caller neither administers the node nor holds a
// role that admits holders there), LOCKED (an ancestor locked the key; on a lockable
// resource-qualified default, the resource or the bare entry, which binds every
// resource, and the decision names the lock's resource; on a qualified intersection,
// the write would leave a locked resource out of a set that still restricts),
// BELOW_MIN_ROLE (the caller lacks the key's role at the node). A holder a
// role admits may write anything an administrator may, a lock included; a consumer
// that wants only administrators to lock checks that before calling. On an error the
// decision is never allowed.
func (e *Engine) CanEdit(
	ctx context.Context, caller types.SettingsCaller, node types.SettingsNode,
	key, resource string, value *structpb.Value,
) (types.SettingsEditDecision, error) {
	spec, err := e.editable(key, resource)
	if err != nil {
		return failed(err)
	}

	if !e.reg.settableAt(spec, node.Kind) {
		return refused(types.SettingsReasonKeyNotAtNode, node, resource), nil
	}

	admin, byRole, err := e.administers(ctx, caller, node, spec)
	if err != nil {
		return failed(err)
	}

	if !admin {
		return refused(types.SettingsReasonNotNodeAdmin, node, resource), nil
	}

	decision, err := e.lockCheck(ctx, spec, node, resource, value)
	if err != nil {
		return failed(err)
	}

	if !decision.Allowed || byRole {
		return decision, nil
	}

	return e.roleCheck(ctx, caller, node, spec, resource)
}

// CheckValue answers whether value may be written to key and resource at node without
// being narrowed by its ancestors. A value on the bare entry of a resource-qualified
// default is CodeInvalidInput, since no resource's walk applies it; a lock-only write
// or a clear of it passes. Otherwise a tighten-only key refuses LOOSER_THAN_ANCESTOR,
// with By the binding ancestor (the zero node for the registry default), when folding
// the ancestors' entries with value changes it. The fold starts from the registry
// default unless an ancestor root (the first ancestor on each axis) stores a value, as
// Resolve reads the key, so a stale looser ancestor below an unset root does not let a
// looser write through. A key without TightenOnly, a clear (a
// nil or null value), a node with no ancestors and the bare entry of a constraint
// always pass; on a qualified intersection the check is per resource. It takes no
// caller: it follows a passing CanEdit and is not an authorization check. A value the
// codec refuses is CodeInvalidInput. On an error the decision is never allowed.
func (e *Engine) CheckValue(
	ctx context.Context,
	node types.SettingsNode,
	key, resource string,
	value *structpb.Value,
) (types.SettingsEditDecision, error) {
	spec, err := e.editable(key, resource)
	if err != nil {
		return failed(err)
	}

	if isBareValue(spec, resource, value) {
		return failed(refuseKey(key, "its bare entry takes no value"))
	}

	if !spec.TightenOnly || !hasValue(value) {
		return allowed(), nil
	}

	value, err = normalized(spec, value)
	if err != nil {
		return failed(err)
	}

	perAxis, err := e.ancestorsOf(ctx, spec, node)
	if err != nil {
		return failed(err)
	}

	if isQualifiedIntersection(spec) {
		return e.checkResource(ctx, spec, perAxis, resource)
	}

	return e.checkNarrowed(ctx, spec, perAxis, node, resource, value)
}

// isBareValue reports whether value is a value written to the bare entry of a
// resource-qualified default, which no resource's walk applies.
func isBareValue(
	spec *types.SettingsSpec, resource string, value *structpb.Value,
) bool {
	return spec.Kind == types.SettingsDefault && spec.ResourceKind != "" &&
		resource == "" && hasValue(value)
}

// editable returns key's spec, refusing a resource on a key that takes none. A
// resource-qualified key accepts "" (its bare entry).
func (e *Engine) editable(key, resource string) (*types.SettingsSpec, error) {
	spec, err := e.reg.lookup(key)
	if err != nil {
		return nil, err
	}

	if resource != "" && spec.ResourceKind == "" {
		return nil, refuseKey(key, "takes no resource")
	}

	return spec, nil
}

// administers reports whether caller may act at node, and whether a holder role, not
// administration, admitted it.
func (e *Engine) administers(
	ctx context.Context, caller types.SettingsCaller, node types.SettingsNode,
	spec *types.SettingsSpec,
) (admin, byRole bool, err error) {
	admin, err = e.graph.Administers(ctx, caller, node)
	if err != nil || admin {
		return admin, false, err
	}

	role := spec.MinRoles[node.Kind]
	if !role.AdmitsHolder {
		return false, false, nil
	}

	holds, err := e.graph.Holds(ctx, caller, node, role.Name)

	return holds, holds, err
}

// roleCheck refuses BELOW_MIN_ROLE when the key names a role at node's kind that the
// caller does not hold.
func (e *Engine) roleCheck(
	ctx context.Context, caller types.SettingsCaller, node types.SettingsNode,
	spec *types.SettingsSpec, resource string,
) (types.SettingsEditDecision, error) {
	role := spec.MinRoles[node.Kind]
	if role.Name == "" {
		return allowed(), nil
	}

	holds, err := e.graph.Holds(ctx, caller, node, role.Name)
	if err != nil {
		return failed(err)
	}

	if !holds {
		return refused(types.SettingsReasonBelowMinRole, node, resource), nil
	}

	return allowed(), nil
}

// ancestorsOf are node's ancestors the key may be set at, per axis whose path holds
// node's kind (a default's own axis only), root first.
func (e *Engine) ancestorsOf(
	ctx context.Context, spec *types.SettingsSpec, node types.SettingsNode,
) ([][]types.SettingsNode, error) {
	out := make([][]types.SettingsNode, 0, len(e.reg.axes))

	for i := range e.reg.axes {
		axis := &e.reg.axes[i]
		if !walksAxis(spec, axis, node.Kind) {
			continue
		}

		ancestors, err := e.graph.Ancestors(ctx, axis.Name, node)
		if err != nil {
			return nil, err
		}

		out = append(out, e.settableOnly(spec, ancestors))
	}

	return out, nil
}

// walksAxis reports whether an edit at a node of kind checks the ancestors on axis:
// the axis holds kind and, for a default, is the default's own axis.
func walksAxis(
	spec *types.SettingsSpec, axis *types.SettingsAxis, kind types.SettingsNodeKind,
) bool {
	if !axis.Holds(kind) {
		return false
	}

	return spec.Kind != types.SettingsDefault || axis.Name == spec.Axis
}

// settableOnly keeps the nodes the key may be set at, in a new slice: the graph's
// reply is never changed.
func (e *Engine) settableOnly(
	spec *types.SettingsSpec, nodes []types.SettingsNode,
) []types.SettingsNode {
	return slices.DeleteFunc(slices.Clone(nodes), func(node types.SettingsNode) bool {
		return !e.reg.settableAt(spec, node.Kind)
	})
}

// lockCheck refuses LOCKED: a default locked at an ancestor, or a qualified
// intersection write that leaves a resource locked above out of a set that still
// restricts. A lock at the node itself never refuses.
func (e *Engine) lockCheck(
	ctx context.Context, spec *types.SettingsSpec, node types.SettingsNode,
	resource string, value *structpb.Value,
) (types.SettingsEditDecision, error) {
	if !spec.Lockable {
		return allowed(), nil
	}

	perAxis, err := e.ancestorsOf(ctx, spec, node)
	if err != nil {
		return failed(err)
	}

	if spec.Kind == types.SettingsDefault {
		return e.defaultLock(ctx, spec, perAxis, resource)
	}

	if resource == "" {
		return allowed(), nil
	}

	return e.resourceLock(ctx, spec, perAxis, node, resource, value)
}

// defaultLock refuses with the first, root-most, ancestor that locks the default,
// judged over the entries the default's walk reads (a bare lock included), in its
// order, and naming the lock's resource.
func (e *Engine) defaultLock(
	ctx context.Context, spec *types.SettingsSpec, perAxis [][]types.SettingsNode,
	resource string,
) (types.SettingsEditDecision, error) {
	for _, ancestors := range perAxis {
		entries, err := e.read(ctx, spec, ancestors, walkResources(spec, resource)...)
		if err != nil {
			return failed(err)
		}

		walk := walkOf(spec, entries, resource)
		if at := firstLocked(walk); at >= 0 {
			lock := &walk[at]

			return refused(types.SettingsReasonLocked, lock.Node, lock.Resource), nil
		}
	}

	return allowed(), nil
}

// firstLocked is the index of the first locking entry, or -1.
func firstLocked(entries []types.SettingsEntry) int {
	return slices.IndexFunc(entries, func(entry types.SettingsEntry) bool {
		return entry.Locked
	})
}

// resourceLock refuses a qualified intersection write whose node, after the write,
// still restricts but leaves out a resource an ancestor locked.
func (e *Engine) resourceLock(
	ctx context.Context, spec *types.SettingsSpec, perAxis [][]types.SettingsNode,
	node types.SettingsNode, resource string, value *structpb.Value,
) (types.SettingsEditDecision, error) {
	own, err := e.read(ctx, spec, []types.SettingsNode{node}, allResources)
	if err != nil {
		return failed(err)
	}

	held := heldAfter(own, resource, value)
	if len(held) == 0 {
		return allowed(), nil
	}

	for _, ancestors := range perAxis {
		entries, err := e.read(ctx, spec, ancestors, allResources)
		if err != nil {
			return failed(err)
		}

		if at := lockedOutside(entries, held); at >= 0 {
			lock := &entries[at]

			return refused(types.SettingsReasonLocked, lock.Node, lock.Resource), nil
		}
	}

	return allowed(), nil
}

// lockedOutside is the index of the first entry that locks a resource held leaves
// out, or -1.
func lockedOutside(entries []types.SettingsEntry, held []string) int {
	return slices.IndexFunc(entries, func(entry types.SettingsEntry) bool {
		return entry.Locked && entry.Resource != "" &&
			!slices.Contains(held, entry.Resource)
	})
}

// heldAfter are the resources a node holds after writing value (nil or a null clears)
// to resource.
func heldAfter(
	own []types.SettingsEntry,
	resource string,
	value *structpb.Value,
) []string {
	var held []string

	for i := range own {
		if own[i].Resource != "" && hasValue(own[i].Value) &&
			own[i].Resource != resource {
			held = append(held, own[i].Resource)
		}
	}

	if hasValue(value) {
		held = append(held, resource)
	}

	return held
}

// normalized is value in the codec's canonical form; a resource-qualified
// intersection's entries carry no value to normalize.
func normalized(
	spec *types.SettingsSpec,
	value *structpb.Value,
) (*structpb.Value, error) {
	if isQualifiedIntersection(spec) {
		return value, nil
	}

	return spec.Codec.Normalize(value)
}

// checkNarrowed reads the ancestors' entries on every axis, each node once, and
// refuses a value their fold would narrow.
func (e *Engine) checkNarrowed(
	ctx context.Context, spec *types.SettingsSpec, perAxis [][]types.SettingsNode,
	node types.SettingsNode, resource string, value *structpb.Value,
) (types.SettingsEditDecision, error) {
	ancestors := dedupe(slices.Concat(perAxis...))
	if len(ancestors) == 0 {
		return allowed(), nil
	}

	entries, err := e.read(ctx, spec, ancestors, resource)
	if err != nil {
		return failed(err)
	}

	return narrowed(spec, entries, ancestorRoots(perAxis), node, resource, value)
}

// ancestorRoots are the first ancestor of each axis, each once: the scope roots an edit
// is judged under, as Resolve reads them.
func ancestorRoots(perAxis [][]types.SettingsNode) []types.SettingsNode {
	roots := make([]types.SettingsNode, 0, len(perAxis))

	for _, ancestors := range perAxis {
		if len(ancestors) > 0 && !slices.Contains(roots, ancestors[0]) {
			roots = append(roots, ancestors[0])
		}
	}

	return roots
}

// dedupe keeps each node's first occurrence, in order.
func dedupe(nodes []types.SettingsNode) []types.SettingsNode {
	out := make([]types.SettingsNode, 0, len(nodes))

	for _, node := range nodes {
		if !slices.Contains(out, node) {
			out = append(out, node)
		}
	}

	return out
}

// narrowed folds the ancestors' entries with value, from the key's floor (its registry
// default unless one of roots sets the key, as Resolve folds it), and refuses when the
// fold changes value, naming the first binding ancestor, or the zero node when the
// floor binds. A union takes no floor; it folds from the registry default when no
// ancestor has a value.
func narrowed(
	spec *types.SettingsSpec, entries []types.SettingsEntry, roots []types.SettingsNode,
	node types.SettingsNode, resource string, value *structpb.Value,
) (types.SettingsEditDecision, error) {
	zero := types.SettingsNode{Kind: "", ID: ""}
	base := slices.DeleteFunc(
		entries,
		func(entry types.SettingsEntry) bool { return !hasValue(entry.Value) },
	)
	floor := floorOf(spec, roots)

	if floor.Value == nil && len(base) == 0 {
		base = []types.SettingsEntry{omission(zero, resource)}
		base[0].Value = spec.Codec.Default
	}

	probe := append(slices.Clone(base), omission(node, resource))

	probe[len(probe)-1].Value = value

	fold := *spec

	fold.ResourceKind = ""

	combined, err := CombineFloored(&fold, probe, floor)
	if err != nil {
		return failed(err)
	}

	if proto.Equal(combined.Value, value) {
		return allowed(), nil
	}

	for _, i := range combined.Binding {
		if i < len(base) {
			return refused(
				types.SettingsReasonLooserThanAncestor,
				base[i].Node,
				resource,
			), nil
		}
	}

	return refused(types.SettingsReasonLooserThanAncestor, zero, resource), nil
}

// checkResource refuses a resource entry when an ancestor restricts and the
// ancestors' fold leaves the resource out; the bare entry always passes.
func (e *Engine) checkResource(
	ctx context.Context,
	spec *types.SettingsSpec,
	perAxis [][]types.SettingsNode,
	resource string,
) (types.SettingsEditDecision, error) {
	if resource == "" {
		return allowed(), nil
	}

	for _, ancestors := range perAxis {
		entries, err := e.read(ctx, spec, ancestors, allResources)
		if err != nil {
			return failed(err)
		}

		if node, ok := leftOut(entries, resource, spec.Lockable); ok {
			return refused(types.SettingsReasonLooserThanAncestor, node, resource), nil
		}
	}

	return allowed(), nil
}

// leftOut returns the first restricting ancestor that leaves resource out with no lock
// guaranteeing it, judged as the fold judges it: the ancestor's own lock, or a lock
// above it, keeps the resource in; a lock below it does not.
func leftOut(
	entries []types.SettingsEntry, resource string, lockable bool,
) (types.SettingsNode, bool) {
	restr := readRestriction(entries, lockable)

	for _, node := range restr.order {
		if _, held := restr.holds[node][resource]; !held &&
			!restr.guaranteed(resource, node) {
			return node, true
		}
	}

	return types.SettingsNode{Kind: "", ID: ""}, false
}
