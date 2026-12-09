package s3

import (
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
)

// Scope selects what the s3 kind lists: the objects under Prefix in Bucket.
type Scope struct {
	// Bucket names the source object-store bucket.
	Bucket string

	// Prefix restricts the listing to objects under this key prefix.
	Prefix string

	// Region is the bucket's region; empty falls back to the client default. The
	// object-store ENDPOINT is deliberately not here: it is app infrastructure (dev
	// MinIO), captured by the composition root's client builder, not a per-connector
	// value.
	Region string
}

// Ensure Scope configures a connector kind.
var _ interfaces.Scope = stdx.Zero[Scope]()

// ScopeKind names the s3 kind.
func (Scope) ScopeKind() interfaces.ConnectorKind {
	return interfaces.ConnectorKindS3
}
