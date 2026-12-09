package s3inventory

import (
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
)

// Scope selects what the s3_inventory kind reads: the objects under Prefix in Bucket,
// as the bucket's S3 Inventory report lists them.
type Scope struct {
	// Bucket names the source bucket the report describes.
	Bucket string

	// Prefix restricts the read to objects under this key prefix.
	Prefix string

	// Region is the buckets' region; empty falls back to the client default.
	Region string

	// InventoryBucket is the bucket holding the report; empty means Bucket.
	InventoryBucket string

	// InventoryManifestKey is the key of the report's manifest.json, e.g.
	// "<prefix>/<source-bucket>/<config-id>/<timestamp>/manifest.json". It pins one
	// report; leave it empty and set InventoryPrefix to read the newest.
	InventoryManifestKey string

	// InventoryPrefix is the report's configuration folder,
	// "<prefix>/<source-bucket>/<config-id>/" with its trailing slash. With no
	// InventoryManifestKey, the source reads the newest report under it whose
	// manifest.checksum is written (S3 writes it beside a finished manifest.json).
	InventoryPrefix string
}

// Ensure Scope configures a connector kind.
var _ interfaces.Scope = stdx.Zero[Scope]()

// ScopeKind names the s3_inventory kind.
func (Scope) ScopeKind() interfaces.ConnectorKind {
	return interfaces.ConnectorKindS3Inventory
}
