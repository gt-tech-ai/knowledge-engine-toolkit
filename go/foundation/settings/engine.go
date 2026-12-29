package settings

import (
	"cmp"
	"context"
	"slices"

	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// allResources asks SettingsEntries.At for every resource of a key.
const allResources = "*"

// scope are a request's applicable nodes per registry axis, in axis order, root first.
type scope [][]types.SettingsNode

// Engine resolves keys and checks edits over a consumer's graph and values store. It
// holds no state of its own, so one engine serves every request concurrently.
type Engine struct {
	// graph answers applicability, ancestry and roles.
	graph interfaces.SettingsGraph

	// entries reads stored values.
	entries interfaces.SettingsEntries

	// reg holds the validated keys and axes.
	reg *Registry
}

// New returns an engine over reg, reading the consumer's graph and entries.
func New(
	reg *Registry, graph interfaces.SettingsGraph, entries interfaces.SettingsEntries,
) *Engine {
	return &Engine{graph: graph, entries: entries, reg: reg}
}

// Resolve returns key's effective value for req and resource ("" for an unqualified
// key), with its provenance. It reads the graph once and the values store once per
// resource it needs: the asked one, and on a lockable resource-qualified default also
// the bare entry, whose lock binds every resource.
func (e *Engine) Resolve(
	ctx context.Context, req types.SettingsContext, key, resource string,
) (types.SettingsResolved, error) {
	var zero types.SettingsResolved

	spec, err := e.keyed(key, resource)
	if err != nil {
		return zero, err
	}

	inScope, err := e.scope(ctx, req)
	if err != nil {
		return zero, err
	}

	read := walkResources(spec, resource)
	if isQualifiedIntersection(spec) {
		read = []string{allResources}
	}

	entries, err := e.read(ctx, spec, e.nodesOf(spec, inScope), read...)
	if err != nil {
		return zero, err
	}

	return e.resolveFrom(spec, inScope, entries, resource)
}

// ResolveSet returns a resource-qualified key's members for req, each with its own
// provenance, or the universe flag when nothing restricts a qualified intersection.
// The members come from the resources some entry names: a lock on the bare entry binds
// each of them but adds none. A key without a resource kind is CodeInvalidInput.
func (e *Engine) ResolveSet(
	ctx context.Context, req types.SettingsContext, key string,
) (types.SettingsSet, error) {
	set := types.SettingsSet{
		Members:  map[string]types.SettingsResolved{},
		Universe: false,
	}

	spec, err := e.reg.lookup(key)
	if err != nil {
		return set, err
	}

	if spec.ResourceKind == "" {
		return set, refuseKey(key, "has no resource kind")
	}

	inScope, err := e.scope(ctx, req)
	if err != nil {
		return set, err
	}

	entries, err := e.read(ctx, spec, e.nodesOf(spec, inScope), allResources)
	if err != nil {
		return set, err
	}

	set.Members, err = e.members(spec, inScope, entries)
	set.Universe = err == nil && isQualifiedIntersection(spec) &&
		!restricts(e.axisEntries(spec, inScope, entries))

	return set, err
}

// scope reads the request's applicable nodes once. An axis the graph omits has no
// nodes; an axis name the registry does not declare is CodeInternal (the graph and the
// registry disagree).
func (e *Engine) scope(ctx context.Context, req types.SettingsContext) (scope, error) {
	applicable, err := e.graph.Applicable(ctx, req)
	if err != nil {
		return nil, err
	}

	for name := range applicable {
		if _, known := e.reg.Axis(name); !known {
			return nil, apperr.New(
				apperr.CodeInternal, "settings: the graph returned unknown axis "+name,
			)
		}
	}

	out := make(scope, len(e.reg.axes))
	for i := range e.reg.axes {
		out[i] = applicable[e.reg.axes[i].Name]
	}

	return out, nil
}

// keyed returns the spec of key and refuses a resource the key does not take, or a
// missing one on a key that needs one.
func (e *Engine) keyed(key, resource string) (*types.SettingsSpec, error) {
	spec, err := e.reg.lookup(key)
	if err != nil {
		return nil, err
	}

	if resource != "" && spec.ResourceKind == "" {
		return nil, refuseKey(key, "takes no resource")
	}

	if resource == "" && spec.ResourceKind != "" {
		return nil, refuseKey(key, "needs a "+spec.ResourceKind)
	}

	return spec, nil
}

// members resolves every resource the entries name and keeps the ones in the set.
func (e *Engine) members(
	spec *types.SettingsSpec, inScope scope, entries []types.SettingsEntry,
) (map[string]types.SettingsResolved, error) {
	out := map[string]types.SettingsResolved{}

	for _, resource := range resourcesOf(entries) {
		resolved, err := e.resolveFrom(spec, inScope, entries, resource)
		if err != nil {
			return out, err
		}

		if member(spec, &resolved) {
			out[resource] = resolved
		}
	}

	return out, nil
}

// nodesOf are the request's nodes the key may be set at, in axis order, root first,
// each once; settableAt keeps a default to its own axis, without its constraint-only
// kinds.
func (e *Engine) nodesOf(spec *types.SettingsSpec, inScope scope) []types.SettingsNode {
	var out []types.SettingsNode

	for i := range e.reg.axes {
		for _, node := range inScope[i] {
			if e.reg.settableAt(spec, node.Kind) && !slices.Contains(out, node) {
				out = append(out, node)
			}
		}
	}

	return out
}

// read fetches the key's entries at nodes for each of resources, one store call per
// resource, and orders them: by node, as nodes lists them, then by resource. Entries
// at other nodes or for a resource not asked for are dropped. It works on a copy: the
// store's reply is never changed.
func (e *Engine) read(
	ctx context.Context,
	spec *types.SettingsSpec,
	nodes []types.SettingsNode,
	resources ...string,
) ([]types.SettingsEntry, error) {
	if len(nodes) == 0 {
		return nil, nil
	}

	var entries []types.SettingsEntry

	for _, resource := range resources {
		reply, err := e.entries.At(ctx, nodes, spec.Name, resource)
		if err != nil {
			return nil, err
		}

		entries = append(entries, reply...)
	}

	every := slices.Contains(resources, allResources)

	entries = slices.DeleteFunc(entries, func(entry types.SettingsEntry) bool {
		return !slices.Contains(nodes, entry.Node) ||
			(!every && !slices.Contains(resources, entry.Resource))
	})

	slices.SortStableFunc(entries, func(a, b types.SettingsEntry) int {
		return cmp.Or(
			cmp.Compare(slices.Index(nodes, a.Node), slices.Index(nodes, b.Node)),
			cmp.Compare(a.Resource, b.Resource),
		)
	})

	return entries, nil
}

// resolveFrom resolves one resource from the entries already read.
func (e *Engine) resolveFrom(
	spec *types.SettingsSpec,
	inScope scope,
	entries []types.SettingsEntry,
	resource string,
) (types.SettingsResolved, error) {
	if isQualifiedIntersection(spec) {
		return resolveQualified(
			spec,
			e.axisEntries(spec, inScope, entries),
			resource,
		), nil
	}

	if spec.Kind == types.SettingsDefault {
		return resolveDefault(spec, walkOf(spec, entries, resource), resource), nil
	}

	own := slices.DeleteFunc(slices.Clone(entries), func(entry types.SettingsEntry) bool {
		return entry.Resource != resource
	})

	floor := floorOf(spec, e.scopeRoots(spec, inScope))

	return resolveConstraint(spec, own, resource, floor)
}

// scopeRoots are, per registry axis, the first node of the request's path on that axis
// at which the key may be set, each once: the nodes a tighten-only key's value may be
// set at without a floor. On two axes that share their root this is that root once; on
// two axes with different roots each counts, so a value at either root turns the floor
// off.
func (e *Engine) scopeRoots(
	spec *types.SettingsSpec,
	inScope scope,
) []types.SettingsNode {
	var roots []types.SettingsNode

	for i := range e.reg.axes {
		at := slices.IndexFunc(inScope[i], func(node types.SettingsNode) bool {
			return e.reg.settableAt(spec, node.Kind)
		})
		if at >= 0 && !slices.Contains(roots, inScope[i][at]) {
			roots = append(roots, inScope[i][at])
		}
	}

	return roots
}

// floorOf is the floor of a tighten-only constraint, its registry default with roots;
// any other key, a union and a resource-qualified intersection fold with no floor.
func floorOf(spec *types.SettingsSpec, roots []types.SettingsNode) Floor {
	none := Floor{Value: nil, Roots: nil}
	if !spec.TightenOnly || spec.Kind != types.SettingsConstraint ||
		spec.Op == types.SettingsUnion || isQualifiedIntersection(spec) ||
		spec.Codec == nil {
		return none
	}

	return Floor{Value: spec.Codec.Default, Roots: roots}
}

// bareLockBinds reports whether a lock on spec's bare entry binds every resource: the
// key is a lockable resource-qualified default.
func bareLockBinds(spec *types.SettingsSpec) bool {
	return spec.Kind == types.SettingsDefault && spec.ResourceKind != "" && spec.Lockable
}

// walkResources are the resources a default's walk for resource reads: the resource,
// and its bare entry when a bare lock binds it.
func walkResources(spec *types.SettingsSpec, resource string) []string {
	if resource != "" && bareLockBinds(spec) {
		return []string{resource, ""}
	}

	return []string{resource}
}

// walkOf are the entries a default's walk reads for resource, from entries ordered by
// node: the resource's own and, when a bare lock binds it, every locked bare entry,
// placed after the resource's entries at the same node so that node's own value and
// lock come first. The walk takes a value only from the resource's own entries.
func walkOf(
	spec *types.SettingsSpec, entries []types.SettingsEntry, resource string,
) []types.SettingsEntry {
	var out, bare []types.SettingsEntry

	for at := range entries {
		entry := &entries[at]

		out, bare = flushBare(out, bare, entry.Node)

		if entry.Resource == resource {
			out = append(out, *entry)
		}

		if isBareLock(spec, entry, resource) {
			bare = append(bare, *entry)
		}
	}

	return append(out, bare...)
}

// flushBare moves the bare locks held back into out once the walk reaches another
// node than theirs.
func flushBare(
	out, bare []types.SettingsEntry, node types.SettingsNode,
) (walk, held []types.SettingsEntry) {
	if len(bare) > 0 && bare[0].Node != node {
		return append(out, bare...), nil
	}

	return out, bare
}

// isBareLock reports whether entry is a locked bare entry that binds resource.
func isBareLock(
	spec *types.SettingsSpec, entry *types.SettingsEntry, resource string,
) bool {
	return resource != "" && entry.Resource == "" && entry.Locked && bareLockBinds(spec)
}

// member reports whether a resolved resource belongs to the key's set: a qualified
// intersection or union admits it; any other key has a value for it, or a lock
// shadows an entry that holds a value for it (an override kept but not applied).
func member(spec *types.SettingsSpec, resolved *types.SettingsResolved) bool {
	if spec.Op == types.SettingsIntersection || spec.Op == types.SettingsUnion {
		return resolved.Value.GetBoolValue()
	}

	return len(resolved.Applied) > 0 || !resolved.Source.IsZero() ||
		slices.ContainsFunc(resolved.Shadowed, func(entry types.SettingsEntry) bool {
			return hasValue(entry.Value)
		})
}

// resourcesOf are the resources the entries name, sorted, the bare entry left out.
func resourcesOf(entries []types.SettingsEntry) []string {
	var out []string

	for i := range entries {
		if entries[i].Resource != "" {
			out = append(out, entries[i].Resource)
		}
	}

	slices.Sort(out)

	return slices.Compact(out)
}

// isQualifiedIntersection reports whether spec folds over its resources.
func isQualifiedIntersection(spec *types.SettingsSpec) bool {
	return spec.ResourceKind != "" && spec.Op == types.SettingsIntersection
}

// newResolved is a resolve of key and resource with no value yet.
func newResolved(spec *types.SettingsSpec, resource string) types.SettingsResolved {
	return types.SettingsResolved{
		Value:    spec.Codec.Default,
		Key:      spec.Name,
		Resource: resource,
		Shadowed: nil,
		Applied:  nil,
		Binding:  nil,
		Source:   types.SettingsNode{Kind: "", ID: ""},
		LockedBy: types.SettingsNode{Kind: "", ID: ""},
		Commits:  nil,
	}
}

// addCommit appends commit once, skipping an empty one.
func addCommit(commits []string, commit string) []string {
	if commit == "" || slices.Contains(commits, commit) {
		return commits
	}

	return append(commits, commit)
}

// resolveDefault walks a default's entries root first: the deepest value wins, and the
// first lock stops the walk, shadowing every entry below its node.
func resolveDefault(
	spec *types.SettingsSpec, entries []types.SettingsEntry, resource string,
) types.SettingsResolved {
	res := newResolved(spec, resource)
	source, lock := walkDefault(spec, entries, resource)

	if source >= 0 {
		res.Value, res.Source = entries[source].Value, entries[source].Node
	}

	if lock >= 0 {
		res.LockedBy = entries[lock].Node

		for at := range entries {
			if below(entries, lock, at) {
				res.Shadowed = append(res.Shadowed, entries[at])
			}
		}
	}

	res.Commits = defaultCommits(entries, source, lock)

	return res
}

// below reports whether the entry at index at lies below the node of the lock at index
// lock: after it in the walk, at another node.
func below(entries []types.SettingsEntry, lock, at int) bool {
	return lock >= 0 && at > lock && entries[at].Node != entries[lock].Node
}

// walkDefault returns the index of the deepest value of resource at or above the first
// lock, and of that lock; each is -1 when there is none. A null value is no value: the
// walk skips it as it skips an absent one, and a bare entry's value never applies to a
// resource.
func walkDefault(
	spec *types.SettingsSpec, entries []types.SettingsEntry, resource string,
) (source, lock int) {
	source = -1

	for index := range entries {
		if hasValue(entries[index].Value) && entries[index].Resource == resource {
			source = index
		}

		if entries[index].Locked && spec.Lockable {
			return source, index
		}
	}

	return source, -1
}

// defaultCommits are the commits of the source, the lock and every shadowed entry.
func defaultCommits(entries []types.SettingsEntry, source, lock int) []string {
	var commits []string

	for at := range entries {
		if at == source || at == lock || below(entries, lock, at) {
			commits = addCommit(commits, entries[at].Commit)
		}
	}

	return commits
}

// resolveConstraint folds a constraint's entries for one resource from floor (a
// tighten-only key's registry default, unless a scope root sets the key). A qualified
// union resolves one resource to whether any entry names it. When the floor binds,
// Binding is empty and Source is the zero node.
func resolveConstraint(
	spec *types.SettingsSpec, entries []types.SettingsEntry, resource string, floor Floor,
) (types.SettingsResolved, error) {
	res := newResolved(spec, resource)

	fold := *spec
	if spec.Op != types.SettingsUnion {
		fold.ResourceKind = ""
	}

	combined, err := CombineFloored(&fold, entries, floor)
	if err != nil {
		return res, err
	}

	for i := range entries {
		res.Applied = append(
			res.Applied,
			types.SettingsApplied{Entry: entries[i], Holds: false},
		)
		res.Commits = addCommit(res.Commits, entries[i].Commit)
	}

	res.Binding = bindingNodes(entries, combined.Binding)
	res.Value = constraintValue(spec, &combined, res.Value)

	if len(res.Binding) > 0 {
		res.Source = res.Binding[0]
	}

	return res, nil
}

// bindingNodes are the nodes of the binding entries, each once, in entry order.
func bindingNodes(entries []types.SettingsEntry, binding []int) []types.SettingsNode {
	var nodes []types.SettingsNode

	for _, at := range binding {
		if !slices.Contains(nodes, entries[at].Node) {
			nodes = append(nodes, entries[at].Node)
		}
	}

	return nodes
}

// constraintValue is a constraint's resolved value: whether any entry names the
// resource on a qualified union, else the fold, else the default.
func constraintValue(
	spec *types.SettingsSpec, combined *Combined, def *structpb.Value,
) *structpb.Value {
	if spec.Op == types.SettingsUnion && spec.ResourceKind != "" {
		return structpb.NewBoolValue(len(combined.Binding) > 0)
	}

	if combined.Value != nil {
		return combined.Value
	}

	return def
}
