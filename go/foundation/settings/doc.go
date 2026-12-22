// Package settings resolves scoped settings on two kinds of key, with provenance, and
// answers whether a caller may edit one. It does no I/O: the consumer's node graph and
// values store arrive as core/interfaces SettingsGraph and SettingsEntries.
//
// A consumer declares its axes (hierarchies of node kinds, root first; two axes may
// share their root) and its keys (types.SettingsSpec), and NewRegistry validates them
// all at once, so a key that breaks a rule fails at generation or boot:
//
//   - A default lives on one axis. The deepest entry on the request's path wins, but a
//     lock at an ancestor stops the walk; the entries below the lock come back as
//     Shadowed. A lock-only entry (no value) locks what is inherited, the registry
//     default included. A default is never set at a constraint-only kind, and the walk
//     skips one.
//   - A lockable resource-qualified default locks per resource, and a lock on its bare
//     entry (resource "") binds every resource below the locking node: it joins each
//     resource's walk after that node's own entries, so the edit check refuses LOCKED
//     for any resource below it and Resolve reports it as LockedBy. A bare entry's
//     value never applies to a resource, and CheckValue refuses one.
//   - A constraint may be set at any listed node kind on any axis, and every applicable
//     value is enforced, folded by its operator: strictest (by Order: lower, higher, or
//     ancestor, where the empty value is loosest and the first non-empty value, nearest
//     the root, binds),
//     union and intersection over sets (of strings, by text, or of whole numbers, by
//     value), and all (logical AND). A constraint is not lockable, except a
//     resource-qualified intersection, which locks per resource.
//   - A resource-qualified intersection folds over the key's resources: a node with no
//     resource entry (none, or only the bare entry, resource "" and no value) does not
//     restrict; a resource is in when every restricting node holds it or a lock on it
//     guarantees it there. A lock guarantees its resource at the locking node and at
//     every node whose first entry comes after the lock, root first, and only on a
//     lockable key; no restricting node is the universe.
//
// Values pass a codec (types.SettingsCodec): Integer, Number, Bool, Enum, Text,
// StringSet, IntegerSet (a set of whole numbers) and OptionalBool (a boolean that may
// be unset, defaulting to null). A null entry value is no value: the default walk and
// every fold skip it as they skip an absent one, so it neither shadows nor binds, and
// CheckValue takes a null write as a clear. A set item zero is +0.
//
// Locks are judged per axis, the shared root included in each, so "above" means on the
// node's own path. Engine.Resolve returns a key's value with its provenance (Source,
// LockedBy, Shadowed, Applied, Binding and the stored commits), and Key.Get decodes it
// to a Go type, refusing a value resolved for another key; Engine.ResolveSet answers
// membership for a resource-qualified key, universe included.
//
// Combine is the fold alone, and the Python package techai_webutils.foundation.settings
// folds the same way; testdata/settings/combine_vectors.json pins both.
//
// Engine.CanEdit refuses in a fixed order, so the reason is deterministic:
// KEY_NOT_AT_NODE, NOT_NODE_ADMIN, LOCKED, BELOW_MIN_ROLE. A key's minimum role at a
// node kind may admit its holders in place of administering the node, and such a
// holder edits as an administrator would, a lock included: a consumer that wants only
// administrators to lock checks that before calling. Engine.CheckValue refuses
// LOOSER_THAN_ANCESTOR for a tighten-only key's value its ancestors would narrow; it
// takes no caller and follows a passing CanEdit, so it is not an authorization check.
// On an error, neither returns an allowed decision.
//
// Errors carry a code: a bad spec, an unknown key, a resource on an unqualified key or
// a bad value is CodeInvalidInput; an error from the graph or the values store comes
// back with its own code.
package settings
