package settings

import (
	"maps"
	"slices"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// Registry holds a validated set of axes and keys. It is read-only once built, so one
// registry serves every request concurrently.
type Registry struct {
	// specs are the keys by name.
	specs map[string]*types.SettingsSpec

	// axisAt is each axis's place in axes.
	axisAt map[string]int

	// axes are the axes in declared order, the order every resolve reports in.
	axes []types.SettingsAxis
}

// NewRegistry validates axes and specs together and returns the registry, or the first
// refusal as CodeInvalidInput naming the axis or key and the rule it breaks.
func NewRegistry(
	axes []types.SettingsAxis,
	specs []types.SettingsSpec,
) (*Registry, error) {
	reg := &Registry{
		specs:  make(map[string]*types.SettingsSpec, len(specs)),
		axisAt: make(map[string]int, len(axes)),
		axes:   make([]types.SettingsAxis, 0, len(axes)),
	}

	for i := range axes {
		err := reg.addAxis(&axes[i])
		if err != nil {
			return nil, err
		}
	}

	for i := range specs {
		err := reg.addSpec(&specs[i])
		if err != nil {
			return nil, err
		}
	}

	return reg, nil
}

// Spec returns a copy of the key named name: changing its nodes or roles changes
// nothing the registry resolves. An unknown name is CodeInvalidInput.
func (r *Registry) Spec(name string) (types.SettingsSpec, error) {
	var zero types.SettingsSpec

	spec, err := r.lookup(name)
	if err != nil {
		return zero, err
	}

	return copySpec(spec), nil
}

// copySpec is spec with its own nodes and roles; the codec is shared, being functions
// and an immutable default.
func copySpec(spec *types.SettingsSpec) types.SettingsSpec {
	out := *spec

	out.Nodes = slices.Clone(spec.Nodes)
	out.MinRoles = maps.Clone(spec.MinRoles)

	return out
}

// Axis returns the axis named name.
func (r *Registry) Axis(name string) (types.SettingsAxis, bool) {
	var zero types.SettingsAxis

	at, ok := r.axisAt[name]
	if !ok {
		return zero, false
	}

	return r.axes[at], true
}

// lookup returns the registry's own copy of the key named name.
func (r *Registry) lookup(name string) (*types.SettingsSpec, error) {
	spec, ok := r.specs[name]
	if !ok {
		return nil, apperr.New(apperr.CodeInvalidInput, "settings: unknown key "+name)
	}

	return spec, nil
}

// addAxis validates one axis and adds a copy of it.
func (r *Registry) addAxis(axis *types.SettingsAxis) error {
	switch {
	case axis.Name == "":
		return refuseAxis(axis.Name, "an axis needs a name")
	case len(axis.Path) == 0:
		return refuseAxis(axis.Name, "an axis needs a path")
	case axis.IsConstraintOnly(axis.Path[0]):
		return refuseAxis(axis.Name, "the root cannot be constraint-only")
	default:
	}

	if _, dup := r.axisAt[axis.Name]; dup {
		return refuseAxis(axis.Name, "declared twice")
	}

	err := r.checkPath(axis)
	if err != nil {
		return err
	}

	for _, kind := range axis.ConstraintOnly {
		if !axis.Holds(kind) {
			return refuseAxis(
				axis.Name,
				"constraint-only kind "+string(kind)+" is not on the path",
			)
		}
	}

	r.axisAt[axis.Name] = len(r.axes)
	r.axes = append(r.axes, types.SettingsAxis{
		Name:           axis.Name,
		Path:           slices.Clone(axis.Path),
		ConstraintOnly: slices.Clone(axis.ConstraintOnly),
	})

	return nil
}

// checkPath refuses a kind repeated in axis's path, and a kind another axis also
// holds unless it is the root of both: only a shared root keeps every axis a chain the
// resolver can order by depth.
func (r *Registry) checkPath(axis *types.SettingsAxis) error {
	for depth, kind := range axis.Path {
		if slices.Index(axis.Path, kind) != depth {
			return refuseAxis(axis.Name, "kind "+string(kind)+" is repeated in the path")
		}

		if other, ok := r.sharing(kind, depth); ok {
			return refuseAxis(
				axis.Name, "kind "+string(kind)+" is on axis "+other+" too; only a root",
			)
		}
	}

	return nil
}

// sharing names an axis already declared that holds kind, unless kind is the root of
// both (depth 0 here and there).
func (r *Registry) sharing(kind types.SettingsNodeKind, depth int) (string, bool) {
	for at := range r.axes {
		other := &r.axes[at]

		found := slices.Index(other.Path, kind)
		if found > 0 || (found == 0 && depth > 0) {
			return other.Name, true
		}
	}

	return "", false
}

// addSpec validates one key and adds a copy of it.
func (r *Registry) addSpec(spec *types.SettingsSpec) error {
	err := r.checkSpec(spec)
	if err != nil {
		return err
	}

	stored := copySpec(spec)

	r.specs[spec.Name] = &stored

	return nil
}

// checkSpec holds one key to every rule: a name, a codec with a valid default, one
// declaration, its kind's rules and its roles.
func (r *Registry) checkSpec(spec *types.SettingsSpec) error {
	switch {
	case spec.Name == "":
		return refuseKey(spec.Name, "a key needs a name")
	case spec.Codec == nil || spec.Codec.Normalize == nil || spec.Codec.Compare == nil:
		return refuseKey(spec.Name, "a key needs a codec with Normalize and Compare")
	default:
	}

	if _, dup := r.specs[spec.Name]; dup {
		return refuseKey(spec.Name, "declared twice")
	}

	err := checkCodecDefault(spec)
	if err != nil {
		return err
	}

	err = r.checkKind(spec)
	if err != nil {
		return err
	}

	return r.checkRoles(spec)
}

// checkCodecDefault refuses a codec with no default, or a default its own Normalize
// refuses: the default is what a key with no entry resolves to and what a tighten-only
// check folds against, so it must be a value the key accepts.
func checkCodecDefault(spec *types.SettingsSpec) error {
	if spec.Codec.Default == nil {
		return refuseKey(spec.Name, "the codec needs a default")
	}

	_, err := spec.Codec.Normalize(spec.Codec.Default)
	if err != nil {
		return refuseKey(spec.Name, "the codec default is refused: "+err.Error())
	}

	return nil
}

// checkKind holds a key to the rules of its kind.
func (r *Registry) checkKind(spec *types.SettingsSpec) error {
	switch spec.Kind {
	case types.SettingsDefault:
		return r.checkDefault(spec)
	case types.SettingsConstraint:
		return r.checkConstraint(spec)
	default:
		return refuseKey(spec.Name, "unknown key kind "+string(spec.Kind))
	}
}

// checkDefault holds a default to its one axis.
func (r *Registry) checkDefault(spec *types.SettingsSpec) error {
	if spec.Axis == "" {
		return refuseKey(spec.Name, "a default needs one axis")
	}

	axis, ok := r.Axis(spec.Axis)
	if !ok {
		return refuseKey(spec.Name, "unknown axis "+spec.Axis)
	}

	if spec.TightenOnly {
		return refuseKey(spec.Name, "a default cannot be tighten-only")
	}

	for _, kind := range spec.Nodes {
		if !axis.Holds(kind) || axis.IsConstraintOnly(kind) {
			return refuseKey(spec.Name, "a default cannot be set at "+string(kind))
		}
	}

	return nil
}

// checkConstraint holds a constraint to its node kinds, its operator and the lock rule.
func (r *Registry) checkConstraint(spec *types.SettingsSpec) error {
	err := r.checkNodes(spec)
	if err != nil {
		return err
	}

	err = checkOperator(spec)
	if err != nil {
		return err
	}

	if spec.Lockable &&
		(spec.ResourceKind == "" || spec.Op != types.SettingsIntersection) {
		return refuseKey(spec.Name, "only a resource-qualified intersection locks")
	}

	return nil
}

// checkNodes refuses a constraint with no node kinds or a kind no axis holds.
func (r *Registry) checkNodes(spec *types.SettingsSpec) error {
	if len(spec.Nodes) == 0 {
		return refuseKey(spec.Name, "a constraint needs node kinds")
	}

	for _, kind := range spec.Nodes {
		if !r.onSomeAxis(kind) {
			return refuseKey(spec.Name, "unknown node kind "+string(kind))
		}
	}

	return nil
}

// checkOperator refuses an unknown operator, a strictest key checkStrictest refuses
// and a tighten-only union.
func checkOperator(spec *types.SettingsSpec) error {
	switch spec.Op {
	case types.SettingsStrictest:
		return checkStrictest(spec)
	case types.SettingsUnion:
		if spec.TightenOnly {
			return refuseKey(spec.Name, "a union cannot be tighten-only")
		}
	case types.SettingsIntersection, types.SettingsAll:
	default:
		return refuseKey(spec.Name, "a constraint needs an operator")
	}

	return nil
}

// checkStrictest refuses strictest with no valid order, and a tighten-only ancestor
// key whose default is not empty: the floor folds as the outermost value, so a
// non-empty default binds below every unset scope root and only a root could set the
// key.
func checkStrictest(spec *types.SettingsSpec) error {
	if !slices.Contains(orders(), spec.Order) {
		return refuseKey(spec.Name, "strictest needs an order")
	}

	if spec.TightenOnly && spec.Order == types.SettingsOrderAncestor &&
		spec.Codec != nil && !isEmpty(spec.Codec.Default) {
		return refuseKey(spec.Name, "a tighten-only ancestor key needs an empty default")
	}

	return nil
}

// orders are the valid SettingsOrder values.
func orders() []types.SettingsOrder {
	return []types.SettingsOrder{
		types.SettingsOrderLower, types.SettingsOrderHigher, types.SettingsOrderAncestor,
	}
}

// checkRoles refuses a nameless role, or a holder role at a kind the key is not set at.
func (r *Registry) checkRoles(spec *types.SettingsSpec) error {
	for kind, role := range spec.MinRoles {
		if role.Name == "" {
			return refuseKey(spec.Name, "the role at "+string(kind)+" needs a name")
		}

		if role.AdmitsHolder && !r.settableAt(spec, kind) {
			return refuseKey(
				spec.Name,
				"a holder role at "+string(kind)+" where the key is not set",
			)
		}
	}

	return nil
}

// onSomeAxis reports whether any axis holds kind.
func (r *Registry) onSomeAxis(kind types.SettingsNodeKind) bool {
	for i := range r.axes {
		if r.axes[i].Holds(kind) {
			return true
		}
	}

	return false
}

// settableAt reports whether the key may be set at a node of kind.
func (r *Registry) settableAt(
	spec *types.SettingsSpec,
	kind types.SettingsNodeKind,
) bool {
	if spec.Kind == types.SettingsConstraint {
		return slices.Contains(spec.Nodes, kind)
	}

	axis, ok := r.Axis(spec.Axis)
	if !ok || !axis.Holds(kind) || axis.IsConstraintOnly(kind) {
		return false
	}

	return len(spec.Nodes) == 0 || slices.Contains(spec.Nodes, kind)
}

// refuseAxis is the refusal of an axis.
func refuseAxis(name, rule string) error {
	return apperr.New(apperr.CodeInvalidInput, "settings: axis "+name+": "+rule)
}

// refuseKey is the refusal of a key.
func refuseKey(name, rule string) error {
	return apperr.New(apperr.CodeInvalidInput, "settings: key "+name+": "+rule)
}
