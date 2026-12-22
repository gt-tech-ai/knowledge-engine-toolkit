package types

import "google.golang.org/protobuf/types/known/structpb"

// SettingsNodeKind names one level of a settings axis. The consumer chooses the names;
// the settings engine (foundation/settings) only compares them.
type SettingsNodeKind string

// SettingsNode is one node of a consumer's settings graph: a kind and an opaque id.
// The zero node stands for the registry itself, the source of a key's built-in default.
type SettingsNode struct {
	// Kind is the node's level.
	Kind SettingsNodeKind

	// ID identifies the node within its kind.
	ID string
}

// IsZero reports whether n is the zero node, which names the registry default.
func (n SettingsNode) IsZero() bool { return n.Kind == "" && n.ID == "" }

// SettingsAxis is one hierarchy of node kinds, root first. Two axes may share their
// root; they are never ranked against each other.
type SettingsAxis struct {
	// Name identifies the axis in a SettingsSpec.
	Name string

	// Path lists the axis's node kinds, root first.
	Path []SettingsNodeKind

	// ConstraintOnly lists the kinds of Path that hold constraints only: a default walk
	// skips them and a default can never be set at one. The root is never one.
	ConstraintOnly []SettingsNodeKind
}

// Holds reports whether kind is on the axis path.
func (a *SettingsAxis) Holds(kind SettingsNodeKind) bool {
	return kindIndex(a.Path, kind) >= 0
}

// IsConstraintOnly reports whether kind holds constraints only on this axis.
func (a *SettingsAxis) IsConstraintOnly(kind SettingsNodeKind) bool {
	return kindIndex(a.ConstraintOnly, kind) >= 0
}

// kindIndex is the position of kind in kinds, or -1.
func kindIndex(kinds []SettingsNodeKind, kind SettingsNodeKind) int {
	for i, k := range kinds {
		if k == kind {
			return i
		}
	}

	return -1
}

// SettingsCodec validates and orders a key's values.
type SettingsCodec struct {
	// Default is the value of a key with no applicable entry.
	Default *structpb.Value

	// Normalize returns the canonical form of a value, or a CodeInvalidInput error.
	Normalize func(value *structpb.Value) (*structpb.Value, error)

	// Compare orders two normalized values: negative, zero or positive.
	Compare func(a, b *structpb.Value) int

	// Name labels the codec in errors.
	Name string
}

// SettingsSpec declares one key. foundation/settings validates a set of them when it
// builds its registry.
type SettingsSpec struct {
	// MinRoles is the role a caller needs at each node kind; a kind absent here needs
	// none beyond administering the node.
	MinRoles map[SettingsNodeKind]SettingsRole

	// Codec validates, orders and defaults the key's values. Required.
	Codec *SettingsCodec

	// Name identifies the key.
	Name string

	// Kind says whether the key is a default or a constraint.
	Kind SettingsKeyKind

	// Axis is a default's one axis.
	Axis string

	// Op folds a constraint's values.
	Op SettingsOperator

	// Order says which value a SettingsStrictest fold keeps.
	Order SettingsOrder

	// ResourceKind, when set, makes every entry name a resource of that kind.
	ResourceKind string

	// Nodes are the node kinds the key may be set at: for a constraint, on any axis;
	// for a default, a subset of its axis path (empty means the whole path).
	Nodes []SettingsNodeKind

	// Lockable lets a default's ancestor lock it, or a resource-qualified intersection
	// lock one resource. On a resource-qualified default a lock is per resource, and a
	// lock on the bare entry binds every resource below its node.
	Lockable bool

	// TightenOnly refuses a constraint value its ancestors would narrow.
	TightenOnly bool
}
