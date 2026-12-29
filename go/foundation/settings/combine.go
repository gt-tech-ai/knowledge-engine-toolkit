package settings

import (
	"slices"

	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// Combined is the fold of a constraint key's entries.
type Combined struct {
	// Value is the folded value; nil when no entry had one (the caller applies the
	// codec default) or when Universe is set.
	Value *structpb.Value

	// Binding are the indexes, into the entries folded, of the entries that bind.
	Binding []int

	// Universe is set on a resource-qualified intersection no node restricts.
	Universe bool
}

// noValue is the fold of nothing.
func noValue() Combined {
	return Combined{Value: nil, Binding: nil, Universe: false}
}

// Combine folds a constraint key's entries, root first, by its operator. Entries with
// no value (a lock-only or bare entry, or a null value) are skipped, except on a
// resource-qualified intersection, where a node restricts when it holds at least one
// resource, a resource is in when every restricting node holds it or a lock on it
// earlier in the entries guarantees it, and no restricting node is the universe.
// Strictest binds every entry equal to the result, except the ancestor order, where
// the first non-empty value binds; union binds every non-empty set, intersection every
// set, all its false values (or every value when none is false). Locks count only on a
// Lockable spec; a lock on a resource guarantees it at its own node and at every node
// whose first entry comes after it. A spec with no codec, an unknown operator,
// strictest with no valid order, or an entry value the codec refuses (a stored enum
// value no longer declared, NaN) is CodeInvalidInput.
func Combine(spec *types.SettingsSpec, entries []types.SettingsEntry) (Combined, error) {
	err := combinable(spec, entries)
	if err != nil {
		return noValue(), err
	}

	qualified := spec.ResourceKind != ""

	switch spec.Op {
	case types.SettingsStrictest:
		return ordered(spec, entries)
	case types.SettingsUnion:
		if qualified {
			return qualifiedUnion(entries), nil
		}

		return union(entries), nil
	case types.SettingsIntersection:
		if qualified {
			return qualifiedIntersection(entries, spec.Lockable), nil
		}

		return intersection(entries), nil
	case types.SettingsAll:
		return all(entries), nil
	default:
		return noValue(), refuseKey(spec.Name, "unknown operator "+string(spec.Op))
	}
}

// Floor is the value a tighten-only fold starts from, and the nodes that may set past
// it. A tighten-only key's registry default is the loosest value any node may hold:
// CombineFloored folds it as the first entry, so a value stored below an unset root
// that is looser than the default cannot bind.
type Floor struct {
	// Value is the floor; nil means no floor, and CombineFloored is Combine.
	Value *structpb.Value

	// Roots are the scope roots: a value stored at one of them turns the floor off,
	// because a root may set any value the codec accepts.
	Roots []types.SettingsNode
}

// CombineFloored folds entries as Combine does, starting from floor. When floor has a
// value and no entry at one of floor.Roots carries a value, the floor is folded as a
// zero-node entry ahead of entries and dropped from Binding afterwards, so the indexes
// still point into entries. An empty Binding with a non-nil Value means the floor
// binds. A union (any value may only widen it) or a resource-qualified intersection
// (it folds per resource, not over values) takes no floor and is CodeInvalidInput, as
// is a floor value the codec refuses.
func CombineFloored(
	spec *types.SettingsSpec, entries []types.SettingsEntry, floor Floor,
) (Combined, error) {
	if floor.Value == nil {
		return Combine(spec, entries)
	}

	err := floorable(spec, floor.Value)
	if err != nil {
		return noValue(), err
	}

	if rootSets(entries, floor.Roots) {
		return Combine(spec, entries)
	}

	seed := types.SettingsEntry{
		Value:    floor.Value,
		Node:     types.SettingsNode{Kind: "", ID: ""},
		Resource: "",
		Commit:   "",
		Locked:   false,
	}

	combined, err := Combine(spec, append([]types.SettingsEntry{seed}, entries...))
	if err != nil {
		return noValue(), err
	}

	binding := make([]int, 0, len(combined.Binding))

	for _, at := range combined.Binding {
		if at > 0 {
			binding = append(binding, at-1)
		}
	}

	combined.Binding = binding

	return combined, nil
}

// floorable refuses a floor on a union or a resource-qualified intersection, on a spec
// with no codec, and a floor value the codec refuses.
func floorable(spec *types.SettingsSpec, value *structpb.Value) error {
	if spec.Op == types.SettingsUnion {
		return refuseKey(spec.Name, "a union takes no floor")
	}

	if spec.Op == types.SettingsIntersection && spec.ResourceKind != "" {
		return refuseKey(spec.Name, "a qualified intersection takes no floor")
	}

	if spec.Codec == nil {
		return refuseKey(spec.Name, "needs a codec")
	}

	_, err := spec.Codec.Normalize(value)
	if err != nil {
		return apperr.Wrap(
			err,
			apperr.CodeInvalidInput,
			"settings: key "+spec.Name+" floor",
		)
	}

	return nil
}

// rootSets reports whether an entry at one of roots carries a value.
func rootSets(entries []types.SettingsEntry, roots []types.SettingsNode) bool {
	for i := range entries {
		if hasValue(entries[i].Value) && slices.Contains(roots, entries[i].Node) {
			return true
		}
	}

	return false
}

// combinable refuses a spec with no codec, and an entry value the key's codec does not
// accept: a fold over a value the registry no longer declares would rank it
// arbitrarily. A null value is no value, so it is not checked.
func combinable(spec *types.SettingsSpec, entries []types.SettingsEntry) error {
	if spec.Codec == nil {
		return refuseKey(spec.Name, "needs a codec")
	}

	for at := range entries {
		if !hasValue(entries[at].Value) {
			continue
		}

		_, err := spec.Codec.Normalize(entries[at].Value)
		if err != nil {
			return apperr.Wrap(
				err, apperr.CodeInvalidInput, "settings: key "+spec.Name+" stored value",
			)
		}
	}

	return nil
}

// valued are the indexes of the entries that carry a value; a null value is no value.
func valued(entries []types.SettingsEntry) []int {
	out := make([]int, 0, len(entries))

	for i := range entries {
		if hasValue(entries[i].Value) {
			out = append(out, i)
		}
	}

	return out
}

// isEmpty reports whether value is the empty value: null, "" or an empty list.
func isEmpty(value *structpb.Value) bool {
	switch kind := value.GetKind().(type) {
	case nil, *structpb.Value_NullValue:
		return true
	case *structpb.Value_StringValue:
		return kind.StringValue == ""
	case *structpb.Value_ListValue:
		return len(kind.ListValue.GetValues()) == 0
	default:
		return false
	}
}

// ordered folds a strictest key, refusing one with no valid order.
func ordered(spec *types.SettingsSpec, entries []types.SettingsEntry) (Combined, error) {
	if !slices.Contains(orders(), spec.Order) {
		return noValue(), refuseKey(spec.Name, "strictest needs an order")
	}

	return strictest(spec, entries), nil
}

// strictest keeps the strictest value by the key's order.
func strictest(spec *types.SettingsSpec, entries []types.SettingsEntry) Combined {
	idx := valued(entries)
	if len(idx) == 0 {
		return noValue()
	}

	if spec.Order == types.SettingsOrderAncestor {
		return nearestRoot(entries, idx)
	}

	best := strictestIndex(spec, entries, idx)
	binding := make([]int, 0, len(idx))

	for _, at := range idx {
		if spec.Codec.Compare(entries[at].Value, entries[best].Value) == 0 {
			binding = append(binding, at)
		}
	}

	return Combined{Value: entries[best].Value, Binding: binding, Universe: false}
}

// strictestIndex is the index, among idx, of the first strictest value by the key's
// lower or higher order.
func strictestIndex(
	spec *types.SettingsSpec, entries []types.SettingsEntry, idx []int,
) int {
	best := idx[0]

	for _, at := range idx[1:] {
		if stricter(spec, entries[at].Value, entries[best].Value) {
			best = at
		}
	}

	return best
}

// stricter reports whether value is strictly stricter than than, by the key's order.
func stricter(spec *types.SettingsSpec, value, than *structpb.Value) bool {
	order := spec.Codec.Compare(value, than)
	if spec.Order == types.SettingsOrderLower {
		return order < 0
	}

	return order > 0
}

// nearestRoot is the ancestor order: the first non-empty value binds; when every value
// is empty, the empty value holds and every entry binds.
func nearestRoot(entries []types.SettingsEntry, idx []int) Combined {
	for _, i := range idx {
		if !isEmpty(entries[i].Value) {
			return Combined{Value: entries[i].Value, Binding: []int{i}, Universe: false}
		}
	}

	return Combined{Value: entries[idx[0]].Value, Binding: idx, Universe: false}
}

// union joins the sets, of strings or of numbers.
func union(entries []types.SettingsEntry) Combined {
	idx := valued(entries)
	if len(idx) == 0 {
		return noValue()
	}

	var items []*structpb.Value

	binding := make([]int, 0, len(idx))

	for _, i := range idx {
		set := listItems(entries[i].Value)
		if len(set) > 0 {
			items = append(items, set...)
			binding = append(binding, i)
		}
	}

	return Combined{Value: itemList(items), Binding: binding, Universe: false}
}

// intersection meets the sets, of strings or of numbers.
func intersection(entries []types.SettingsEntry) Combined {
	idx := valued(entries)
	if len(idx) == 0 {
		return noValue()
	}

	items := slices.Clone(listItems(entries[idx[0]].Value))

	for _, i := range idx[1:] {
		set := listItems(entries[i].Value)

		items = slices.DeleteFunc(
			items,
			func(item *structpb.Value) bool { return !containsItem(set, item) },
		)
	}

	return Combined{Value: itemList(items), Binding: idx, Universe: false}
}

// all is the logical AND of the boolean values.
func all(entries []types.SettingsEntry) Combined {
	idx := valued(entries)
	if len(idx) == 0 {
		return noValue()
	}

	falses := make([]int, 0, len(idx))

	for _, i := range idx {
		if !entries[i].Value.GetBoolValue() {
			falses = append(falses, i)
		}
	}

	if len(falses) > 0 {
		return Combined{
			Value: structpb.NewBoolValue(false), Binding: falses, Universe: false,
		}
	}

	return Combined{Value: structpb.NewBoolValue(true), Binding: idx, Universe: false}
}

// qualifiedUnion is every resource with a valued entry.
func qualifiedUnion(entries []types.SettingsEntry) Combined {
	if len(entries) == 0 {
		return noValue()
	}

	var names []string

	binding := make([]int, 0, len(entries))

	for i := range entries {
		if entries[i].Resource != "" && hasValue(entries[i].Value) {
			names = append(names, entries[i].Resource)
			binding = append(binding, i)
		}
	}

	return Combined{Value: stringList(names), Binding: binding, Universe: false}
}

// qualifiedIntersection folds a resource-qualified intersection over its resources;
// locks count only when lockable.
func qualifiedIntersection(entries []types.SettingsEntry, lockable bool) Combined {
	restr := readRestriction(entries, lockable)
	if len(restr.order) == 0 {
		return Combined{Value: nil, Binding: nil, Universe: true}
	}

	members := slices.DeleteFunc(slices.Clone(restr.resources), func(name string) bool {
		return !restr.admits(name)
	})

	return Combined{Value: stringList(members), Binding: restr.binding, Universe: false}
}

// lockAt is a lock entry on one resource.
type lockAt struct {
	// node is the locking node.
	node types.SettingsNode

	// index is the lock entry's place in the entries.
	index int
}

// restriction reads a resource-qualified intersection's entries.
type restriction struct {
	// holds are, per restricting node, the resources it holds and their entry index.
	holds map[types.SettingsNode]map[string]int

	// first is each node's first entry index.
	first map[types.SettingsNode]int

	// locks are the lock entries per resource, in entry order.
	locks map[string][]lockAt

	// order are the restricting nodes, in entry order.
	order []types.SettingsNode

	// resources are every resource a restricting or lock entry names, in entry order.
	resources []string

	// binding are the indexes of the restricting entries.
	binding []int

	// lockable says whether locked entries count as locks.
	lockable bool
}

// readRestriction indexes entries by node, resource and, when lockable, lock.
func readRestriction(entries []types.SettingsEntry, lockable bool) *restriction {
	restr := &restriction{
		holds:     map[types.SettingsNode]map[string]int{},
		first:     map[types.SettingsNode]int{},
		locks:     map[string][]lockAt{},
		order:     nil,
		resources: nil,
		binding:   nil,
		lockable:  lockable,
	}

	for at := range entries {
		restr.add(&entries[at], at)
	}

	return restr
}

// add indexes the entry at index.
func (r *restriction) add(entry *types.SettingsEntry, index int) {
	if _, seen := r.first[entry.Node]; !seen {
		r.first[entry.Node] = index
	}

	if entry.Resource == "" {
		return
	}

	if entry.Locked && r.lockable {
		r.locks[entry.Resource] = append(
			r.locks[entry.Resource], lockAt{node: entry.Node, index: index},
		)
		r.addResource(entry.Resource)
	}

	if hasValue(entry.Value) {
		r.hold(entry.Node, entry.Resource, index)
	}
}

// hold records that node restricts and holds resource at entry index.
func (r *restriction) hold(node types.SettingsNode, resource string, index int) {
	held, ok := r.holds[node]
	if !ok {
		held = map[string]int{}
		r.holds[node] = held
		r.order = append(r.order, node)
	}

	held[resource] = index
	r.binding = append(r.binding, index)
	r.addResource(resource)
}

// addResource adds resource to the names seen, once.
func (r *restriction) addResource(resource string) {
	if !slices.Contains(r.resources, resource) {
		r.resources = append(r.resources, resource)
	}
}

// guaranteed reports whether a lock keeps resource in at node: node's own lock, or a
// lock at another node that comes before node's first entry (above it on the axis).
func (r *restriction) guaranteed(resource string, node types.SettingsNode) bool {
	for _, lock := range r.locks[resource] {
		if lock.node == node || lock.index < r.first[node] {
			return true
		}
	}

	return false
}

// admits reports whether every restricting node holds resource or a lock guarantees it.
func (r *restriction) admits(resource string) bool {
	for _, node := range r.order {
		if _, held := r.holds[node][resource]; !held && !r.guaranteed(resource, node) {
			return false
		}
	}

	return true
}
