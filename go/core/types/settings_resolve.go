package types

import "google.golang.org/protobuf/types/known/structpb"

// SettingsEntry is one stored value of a key at a node.
type SettingsEntry struct {
	// Value is the stored value; nil for a lock-only entry or the bare entry. A null
	// value is no value, as nil.
	Value *structpb.Value

	// Node is where the value is set.
	Node SettingsNode

	// Resource qualifies the value; "" for an unqualified key or the bare entry.
	Resource string

	// Commit identifies the version that wrote the entry.
	Commit string

	// Locked binds the value to every node below this one on the key's axis. On the
	// bare entry of a lockable resource-qualified default it binds every resource of
	// the key below this node.
	Locked bool
}

// SettingsContext names the request a value is resolved for: its leaf nodes. The
// consumer's graph expands them into every applicable node.
type SettingsContext struct {
	// Leaves are the request's most specific nodes.
	Leaves []SettingsNode
}

// SettingsCaller is the principal an edit check is asked about.
type SettingsCaller struct {
	// ID identifies the caller to the consumer's graph.
	ID string
}

// SettingsApplied is one entry a constraint folded.
type SettingsApplied struct {
	// Entry is the entry folded.
	Entry SettingsEntry

	// Holds says whether the entry's node holds the resolved resource; set on a
	// resource-qualified intersection only.
	Holds bool
}

// SettingsResolved is a key's effective value with its provenance.
type SettingsResolved struct {
	// Value is the effective value.
	Value *structpb.Value

	// Key is the key resolved.
	Key string

	// Resource is the resource resolved, or "".
	Resource string

	// Shadowed are the entries a lock hides: every entry the walk reads at a node below
	// the locking node, a lower lock included.
	Shadowed []SettingsEntry

	// Applied are the entries a constraint folded.
	Applied []SettingsApplied

	// Binding are the nodes whose value binds a constraint.
	Binding []SettingsNode

	// Source is the node the value came from; the zero node for the registry default.
	Source SettingsNode

	// LockedBy is the node whose lock binds the value, or the zero node.
	LockedBy SettingsNode

	// Commits are the commits of every entry used, de-duplicated, in resolve order.
	Commits []string
}
