package types

// SettingsKeyKind says how a key resolves.
type SettingsKeyKind string

const (
	// SettingsDefault is a key on one axis: the deepest value wins and an ancestor may
	// lock it.
	SettingsDefault SettingsKeyKind = "default"
	// SettingsConstraint is a key whose every applicable value is enforced, folded by
	// its operator.
	SettingsConstraint SettingsKeyKind = "constraint"
)

// SettingsOperator folds the values of a constraint key.
type SettingsOperator string

const (
	// SettingsStrictest keeps the strictest value, by the key's SettingsOrder.
	SettingsStrictest SettingsOperator = "strictest"
	// SettingsUnion joins string sets.
	SettingsUnion SettingsOperator = "union"
	// SettingsIntersection meets string sets, or a resource-qualified key's resources.
	SettingsIntersection SettingsOperator = "intersection"
	// SettingsAll is the logical AND of boolean values.
	SettingsAll SettingsOperator = "all"
)

// SettingsOrder says which value a SettingsStrictest fold keeps.
type SettingsOrder string

const (
	// SettingsOrderLower keeps the lowest value by the codec's Compare.
	SettingsOrderLower SettingsOrder = "lower"
	// SettingsOrderHigher keeps the highest value by the codec's Compare.
	SettingsOrderHigher SettingsOrder = "higher"
	// SettingsOrderAncestor treats the empty value as loosest and every other value as
	// equally strict: the first non-empty value, nearest the root, binds, whether a
	// later one equals it or not.
	SettingsOrderAncestor SettingsOrder = "ancestor"
)
