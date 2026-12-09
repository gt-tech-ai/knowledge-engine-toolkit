package interfaces

import (
	"context"
	"fmt"
	"io"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// ConnectorSource is the connector-family read seam any connector type satisfies — an
// object store now (S3), a record system (Salesforce) or a file SaaS (GDrive/SharePoint)
// later. It is deliberately transport-agnostic and AWS-free so it lives in
// dependency-free core; the concrete S3/OAuth clients live in
// go/clients/connector/<type>. It exposes the two reads a connector needs: a bounded
// reachability probe (TestConnection, e.g. to validate newly entered credentials) and the
// resumable, memory-bounded page-by-page listing a sync process crawls (ListPage). It
// does NOT fetch or normalize object BODIES — parsing, embedding and ingesting them is
// the caller's pipeline.
type ConnectorSource interface {
	ConnectionTester

	// ListPage streams one page of the source's objects starting AFTER continuationToken
	// (empty = the start of the listing) and returns the page plus the token to resume
	// from ("" when the listing is exhausted). It is the resumable, memory-bounded
	// primitive a sync process crawls a large source with — holding one page at a time
	// (never the full key list) and checkpointing the token so a crashed sync resumes
	// from the last committed page rather than restarting a million-object crawl. A
	// non-positive limit lets the backend apply its default page size. A failure is a
	// coded error (transient CodeUnavailable vs terminal CodeInvalidInput) so the caller
	// can classify retry-vs-fail.
	ListPage(
		ctx context.Context,
		continuationToken string,
		limit int,
	) (objects []StorageObject, nextToken string, err error)
}

// ConnectorKind selects a connector backend (the family discriminator), mirroring the
// storage tier's Kind pattern. S3 and S3 Inventory now; gdrive/salesforce/… are new
// kinds — a config change, not an edit to the builder's callers or a sync engine.
type ConnectorKind string

// ConnectorKindS3 is the S3-compatible object-store connector: it lists the bucket
// (ListObjectsV2). It is the default an S3 connector keeps.
const ConnectorKindS3 ConnectorKind = "s3"

// ConnectorKindS3Inventory reads the same objects from the bucket's S3 Inventory report
// (manifest.json, then its CSV data files) instead of listing the bucket, so a crawl of
// hundreds of millions of keys costs one GET per data file rather than one LIST per
// 1,000 keys. Its pages and checkpoints are interchangeable with ConnectorKindS3's for
// the caller; the snapshot is as fresh as the latest report.
const ConnectorKindS3Inventory ConnectorKind = "s3_inventory"

// ConnectorKindGitHub lists one branch of a GitHub repository as a GitHub App
// installation sees it: the branch head's recursive git tree, each file an object keyed
// by its path with its blob SHA as the ETag. A crawl stays on the commit its first page
// pinned, so a push mid-crawl never mixes two trees.
const ConnectorKindGitHub ConnectorKind = "github"

// ConnectorKindGit lists a git work tree on a mounted filesystem: its tracked files and
// the untracked files git does not ignore, each an object keyed by its path with the
// SHA-256 of its bytes as the ETag and HEAD (HEAD+worktree when the bytes differ) as its
// Revision. It needs no credential; the consumer decides which root a connector reads.
const ConnectorKindGit ConnectorKind = "git"

// SourceConfig is the primitive, domain-free, AWS-free description a SourceBuilder turns
// into a ConnectorSource: the kind, the credential it reads with (Grant), and what it
// reads (Scope, the kind's own typed config). The consumer maps its own connector record
// + decrypted credentials onto this at its composition root, so this package never
// imports consumer types. The grant's inline material is already-decrypted plaintext
// (the consumer owns encryption-at-rest) held as types.Secret, which formats and
// marshals as ***.
type SourceConfig struct {
	// Scope is the kind's own typed selection config: what to read, never the
	// credential. Its ScopeKind must equal Kind.
	Scope Scope

	// Kind selects the connector backend.
	Kind ConnectorKind

	// Grant is the credential the source reads with: inline material in Grant.AWS (the
	// S3 kinds) or Grant.App (github); the git kind needs none.
	Grant types.Grant
}

// redactedSecret is how a set Secret formats and marshals.
const redactedSecret = "[REDACTED]"

// Secret is a credential held as plaintext in memory that prints as [REDACTED] (an empty
// one as "") under every fmt verb and marshals as text the same way, so a config
// formatted into an error, a log line or a debug dump leaks nothing. Read the plaintext
// with string(s), only where the credential is used.
type Secret string

// Format writes [REDACTED] for a set secret and nothing for an empty one, whatever the
// verb and flags.
func (s Secret) Format(state fmt.State, _ rune) {
	if s != "" {
		_, _ = io.WriteString(state, redactedSecret)
	}
}

// MarshalText returns [REDACTED] for a set secret and nothing for an empty one, so JSON
// and other text encoders never emit the plaintext.
func (s Secret) MarshalText() ([]byte, error) {
	if s == "" {
		return []byte{}, nil
	}

	return []byte(redactedSecret), nil
}

// SourceBuilder builds a ConnectorSource from a SourceConfig, failing loudly on an
// unknown kind (the foundation/logger NewFromConfig pattern). It is the seam the
// connector service depends on and the composition root injects; the concrete builder
// lives in go/clients/connector.
type SourceBuilder interface {
	// Build constructs the ConnectorSource for cfg.Kind. An unknown or empty kind, a
	// missing Scope, a Scope of another kind or type, and a Grant without the material
	// the kind needs (Grant.AWS for the S3 kinds, Grant.App for github) are
	// CodeInvalidInput; a construction failure keeps its own code.
	// cfg must not be nil.
	Build(ctx context.Context, cfg *SourceConfig) (ConnectorSource, error)
}
