package types

// Action is one thing a Sink pushes out to a provider: post a message, create a
// ticket, update a record.
type Action struct {
	// Fields are the action's provider-neutral inputs (text, title, record fields).
	Fields map[string]string `json:"fields,omitempty"`

	// Name names the action ("post_message", "create_ticket").
	Name string `json:"name"`

	// Target is where the action goes (a channel, a project, a record id).
	Target string `json:"target"`
}

// Delivery is what a Sink reports back about a delivered Action.
type Delivery struct {
	// Ref is the provider's id for what the action created or changed; empty when the
	// provider returns none.
	Ref string `json:"ref,omitempty"`
}

// FixtureItem is one item a Seeder writes into a sandbox, with its content and who may
// see it.
type FixtureItem struct {
	// Item is the item's identity and metadata.
	Item Item `json:"item"`

	// ACL is who the item is shared with.
	ACL ACL `json:"acl"`

	// Body is the item's content.
	Body []byte `json:"body,omitempty"`
}

// FixtureSet is the provider-neutral corpus a Seeder renders into a sandbox namespace:
// users, nested groups, and items shared in every way an ACL can say.
type FixtureSet struct {
	// Principals are the users and groups to create.
	Principals []Principal `json:"principals"`

	// Memberships place users and groups in groups.
	Memberships []Membership `json:"memberships"`

	// Items are the items to create.
	Items []FixtureItem `json:"items"`
}
