package types

import "time"

// ItemRef identifies one item within its source: an object key, a file id, a page id.
// It is opaque to everything but the source kind that issued it.
type ItemRef string

// Item is one piece of content a ContentSource yields: its identity and the metadata a
// sync decides by. Its body is read separately, through ContentSource.Fetch.
type Item struct {
	// Modified is when the item last changed; zero when the source does not say.
	Modified time.Time `json:"modified"`

	// Ref identifies the item within its source.
	Ref ItemRef `json:"ref"`

	// Name is the item's display name or path.
	Name string `json:"name,omitempty"`

	// ContentType is the item's MIME type, when the source reports one.
	ContentType string `json:"content_type,omitempty"`

	// Version names the item's content (an ETag, a blob SHA, a revision number): a
	// changed Version means the body changed and must be re-read.
	Version string `json:"version"`

	// Revision is the source revision the item was listed at, so a body read fetches
	// the content the listing saw (a pinned commit); empty when Version already names
	// the content.
	Revision string `json:"revision,omitempty"`

	// Size is the body's size in bytes.
	Size int64 `json:"size"`
}
