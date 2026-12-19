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
// key), with its provenance. It reads the graph once and the values store once.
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

	read := resource
	if isQualifiedIntersection(spec) {
		read = allResources
	}

	entries, err := e.read(ctx, spec, e.nodesOf(spec, inScope), read)
	if err != nil {
		return zero, err
	}

	return e.resolveFrom(spec, inScope, entries, resource)
}

// ResolveSet returns a resource-qualified key's members for req, each with its own
// provenance, or the universe flag when nothing restricts a qualified intersection.
// A key without a resource kind is CodeInvalidInput.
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

// read fetches the key's entries at nodes and orders them: by node, as nodes lists
// them, then by resource. Entries at other nodes or for another resource are dropped.
// It works on a copy: the store's reply is never changed.
func (e *Engine) read(
	ctx context.Context,
	spec *types.SettingsSpec,
	nodes []types.SettingsNode,
	resource string,
) ([]types.SettingsEntry, error) {
	if len(nodes) == 0 {
		return nil, nil
	}

	entries, err := e.entries.At(ctx, nodes, spec.Name, resource)
	if err != nil {
		return nil, err
	}

	entries = slices.DeleteFunc(
		slices.Clone(entries),
		func(entry types.SettingsEntry) bool {
			return !slices.Contains(nodes, entry.Node) ||
				(resource != allResources && entry.Resource != resource)
		},
	)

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

	own := slices.DeleteFunc(slices.Clone(entries), func(entry types.SettingsEntry) bool {
		return entry.Resource != resource
	})

	if spec.Kind == types.SettingsDefault {
		return resolveDefault(spec, own, resource), nil
	}

	return resolveConstraint(spec, own, resource)
}

// member reports whether a resolved resource belongs to the key's set: a qualified
// intersection or union admits it; any other key has a value for it.
func member(spec *types.SettingsSpec, resolved *types.SettingsResolved) bool {
	if spec.Op == types.SettingsIntersection || spec.Op == types.SettingsUnion {
		return resolved.Value.GetBoolValue()
	}

	return len(resolved.Applied) > 0 || !resolved.Source.IsZero()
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
// first lock stops the walk, shadowing every entry below it.
func resolveDefault(
	spec *types.SettingsSpec, entries []types.SettingsEntry, resource string,
) types.SettingsResolved {
	res := newResolved(spec, resource)
	source, lock := walkDefault(spec, entries)

	if source >= 0 {
		res.Value, res.Source = entries[source].Value, entries[source].Node
	}

	if lock >= 0 {
		res.LockedBy = entries[lock].Node
		res.Shadowed = append(res.Shadowed, entries[lock+1:]...)
	}

	res.Commits = defaultCommits(entries, source, lock)

	return res
}

// walkDefault returns the index of the deepest value at or above the first lock, and
// of that lock; each is -1 when there is none. A null value is no value: the walk
// skips it as it skips an absent one.
func walkDefault(
	spec *types.SettingsSpec, entries []types.SettingsEntry,
) (source, lock int) {
	source = -1

	for index := range entries {
		if hasValue(entries[index].Value) {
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
		if at == source || at == lock || (lock >= 0 && at > lock) {
			commits = addCommit(commits, entries[at].Commit)
		}
	}

	return commits
}

// resolveConstraint folds a constraint's entries for one resource. A qualified union
// resolves one resource to whether any entry names it.
func resolveConstraint(
	spec *types.SettingsSpec, entries []types.SettingsEntry, resource string,
) (types.SettingsResolved, error) {
	res := newResolved(spec, resource)

	fold := *spec
	if spec.Op != types.SettingsUnion {
		fold.ResourceKind = ""
	}

	combined, err := Combine(&fold, entries)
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
