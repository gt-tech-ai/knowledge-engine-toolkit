package types

// Cursor is a source's opaque position in its change stream (a delta link, a page
// token, a watermark, an S3 continuation token). Only the source kind that issued it
// reads it; the engine persists it verbatim. Empty means "from the start".
type Cursor string

// ChangeKind is what happened to an item.
type ChangeKind string

const (
	// ChangeUpsert is an item created or edited: Change.Item is set, and Change.ACL is
	// set when the provider gave the item's permissions with it.
	ChangeUpsert ChangeKind = "upsert"

	// ChangeDelete is an item removed from the source: only Change.Ref is set.
	ChangeDelete ChangeKind = "delete"

	// ChangeACL is a permission-only change: Change.ACL is set, and the item is
	// re-stamped without being re-read or re-embedded.
	ChangeACL ChangeKind = "acl"
)

// Change is one change to one item.
type Change struct {
	// Item is the item's metadata; set only for ChangeUpsert.
	Item *Item `json:"item,omitempty"`

	// ACL is the item's access list. For ChangeACL it is required. For ChangeUpsert, nil
	// means the provider did not give it: the caller resolves it with
	// ContentSource.Permissions, and until then the item is visible to no one (fail closed).
	// A non-nil empty ACL grants access to nobody.
	ACL *ACL `json:"acl,omitempty"`

	// Kind is what happened.
	Kind ChangeKind `json:"kind"`

	// Ref identifies the changed item.
	Ref ItemRef `json:"ref"`
}

// ChangePage is one page of a source's changes, in the order the source reports them.
type ChangePage struct {
	// NextCursor is where the next call resumes. With HasMore true, call again with it
	// now. With HasMore false and NextCursor non-empty, the source is caught up: persist
	// the cursor (a delta token) and resume from it at the next sync. With HasMore false
	// and NextCursor empty, the source has nothing to resume from, and the next sync
	// starts over.
	NextCursor Cursor `json:"next_cursor"`

	// Changes are the page's changes.
	Changes []Change `json:"changes"`

	// HasMore reports that more changes are ready now, at NextCursor.
	HasMore bool `json:"has_more"`
}

// DirectoryPage is one page of a provider directory's principals and memberships, with
// its own cursor (same semantics as ChangePage's).
type DirectoryPage struct {
	// NextCursor is where the next call resumes; see ChangePage.NextCursor.
	NextCursor Cursor `json:"next_cursor"`

	// Principals are the users and groups added or changed.
	Principals []Principal `json:"principals"`

	// Memberships are the group memberships added, nested groups included.
	Memberships []Membership `json:"memberships"`

	// Removed are the principals deleted from the directory.
	Removed []Principal `json:"removed"`

	// HasMore reports that more of the directory is ready now, at NextCursor.
	HasMore bool `json:"has_more"`
}
