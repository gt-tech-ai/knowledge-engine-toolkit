package types

// SettingsRole is the minimum role a caller needs to edit a key at one node kind.
type SettingsRole struct {
	// Name is the role, opaque to the engine; SettingsGraph.Holds answers it.
	Name string

	// AdmitsHolder lets a holder of the role edit at a node it does not administer.
	AdmitsHolder bool
}

// SettingsSet is the set-valued resolve of a resource-qualified key.
type SettingsSet struct {
	// Members are the resources in the result, each with its own provenance. Under
	// Universe it is a partial listing: only the resources some entry names, while every
	// other resource is in as well.
	Members map[string]SettingsResolved

	// Universe is true when nothing restricts the key: every resource is in.
	Universe bool
}

// SettingsEditReason is why an edit was refused.
type SettingsEditReason int

const (
	// SettingsReasonNone marks an allowed edit.
	SettingsReasonNone SettingsEditReason = iota
	// SettingsReasonKeyNotAtNode means the key cannot be set at this node kind.
	SettingsReasonKeyNotAtNode
	// SettingsReasonNotNodeAdmin means the caller does not administer the node.
	SettingsReasonNotNodeAdmin
	// SettingsReasonLocked means an ancestor locked the key.
	SettingsReasonLocked
	// SettingsReasonBelowMinRole means the caller lacks the key's minimum role.
	SettingsReasonBelowMinRole
	// SettingsReasonLooserThanAncestor means an ancestor's value would narrow this one.
	SettingsReasonLooserThanAncestor
)

// String returns the reason's upper-snake wire name.
func (r SettingsEditReason) String() string {
	switch r {
	case SettingsReasonNone:
		return ""
	case SettingsReasonKeyNotAtNode:
		return "KEY_NOT_AT_NODE"
	case SettingsReasonNotNodeAdmin:
		return "NOT_NODE_ADMIN"
	case SettingsReasonLocked:
		return "LOCKED"
	case SettingsReasonBelowMinRole:
		return "BELOW_MIN_ROLE"
	case SettingsReasonLooserThanAncestor:
		return "LOOSER_THAN_ANCESTOR"
	}

	return "UNKNOWN"
}

// SettingsEditDecision answers an edit or value check.
type SettingsEditDecision struct {
	// By is the node that caused a refusal: the node itself, or a locking or binding
	// ancestor.
	By SettingsNode

	// Resource is the resource a refusal is about: for LOCKED, the locking entry's
	// resource ("" for a bare lock, which binds every resource); otherwise the resource
	// written, "" for an unqualified key or the bare entry.
	Resource string

	// Reason is why the edit was refused; SettingsReasonNone when allowed.
	Reason SettingsEditReason

	// Allowed is true when the edit may proceed.
	Allowed bool
}
