package types

// PrincipalKind is what kind of provider principal an ACL entry grants.
type PrincipalKind string

const (
	// PrincipalUser is one provider user.
	PrincipalUser PrincipalKind = "user"

	// PrincipalGroup is a provider group; its members are read by a Directory and
	// expanded by a PermissionGraph, nested groups included.
	PrincipalGroup PrincipalKind = "group"

	// PrincipalTenant is "anyone in the provider tenant".
	PrincipalTenant PrincipalKind = "tenant"

	// PrincipalLink is "anyone with the link".
	PrincipalLink PrincipalKind = "link"

	// PrincipalGuest is an external guest of the provider tenant.
	PrincipalGuest PrincipalKind = "guest"
)

// Principal is a provider-side identity: a user, a group, or one of the broad
// audiences an item can be shared with. A provider user maps to a platform user only
// through the consumer's identity map; an unmapped principal grants nothing.
type Principal struct {
	// Provider names the provider the principal belongs to.
	Provider string `json:"provider"`

	// Kind is what the principal is.
	Kind PrincipalKind `json:"kind"`

	// ID is the provider's id for the principal; empty for PrincipalTenant and
	// PrincipalLink, which the provider (and the grant's account) identify.
	ID string `json:"id,omitempty"`

	// Name is the principal's display name.
	Name string `json:"name,omitempty"`

	// Email is a user's email, the key an identity map matches a verified platform
	// identity on.
	Email string `json:"email,omitempty"`
}

// ACL is an item's access list in provider principals, with inherited permissions
// already resolved. An empty ACL grants access to nobody. Where an ACL may be absent it
// is held as *ACL: nil means "not known yet", and an item with an unknown ACL is
// visible to no one until it resolves (fail closed).
type ACL struct {
	// Principals are the principals the item is shared with.
	Principals []Principal `json:"principals"`
}

// Membership says Member belongs to Group (Member may itself be a group).
type Membership struct {
	// Group is the containing group.
	Group Principal `json:"group"`

	// Member is the user or group inside it.
	Member Principal `json:"member"`
}

// Tuple is one relation a PermissionGraph stores: Subject holds Relation on Object
// ("user u-1 is a viewer of item drive/doc-1", "group g-2 is a member of group g-1").
type Tuple struct {
	// Subject is the principal holding the relation.
	Subject Principal `json:"subject"`

	// Object is the item ref or group id the relation is on.
	Object string `json:"object"`

	// Relation names the relation ("viewer", "member").
	Relation string `json:"relation"`
}
