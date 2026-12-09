package github

import (
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
)

// Scope selects what the github kind lists: one branch of one repository, filtered by
// path globs.
type Scope struct {
	// Owner is the repository's owner, a user or organization login.
	Owner string

	// Repo is the repository's name.
	Repo string

	// Branch is the branch listed; empty means the repository's default branch.
	Branch string

	// IncludeGlobs keeps only the paths matching at least one pattern; empty keeps
	// every path. A "**" segment matches any number of whole segments.
	IncludeGlobs []string

	// ExcludeGlobs drops the paths matching any pattern, after IncludeGlobs.
	ExcludeGlobs []string
}

// Ensure Scope configures a connector kind.
var _ interfaces.Scope = stdx.Zero[Scope]()

// ScopeKind names the github kind.
func (Scope) ScopeKind() interfaces.ConnectorKind {
	return interfaces.ConnectorKindGitHub
}
