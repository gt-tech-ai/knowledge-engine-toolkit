package git

import (
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
)

// Scope selects what the git kind lists: one work tree on a mounted filesystem,
// filtered by path globs.
type Scope struct {
	// Root is the work tree's directory. The consumer sets it from its own platform
	// config, never from tenant input.
	Root string

	// IncludeGlobs keeps only the paths matching at least one pattern; empty keeps
	// every path. A "**" segment matches any number of whole segments.
	IncludeGlobs []string

	// ExcludeGlobs drops the paths matching any pattern, after IncludeGlobs.
	ExcludeGlobs []string
}

// Ensure Scope configures a connector kind.
var _ interfaces.Scope = stdx.Zero[Scope]()

// ScopeKind names the git kind.
func (Scope) ScopeKind() interfaces.ConnectorKind {
	return interfaces.ConnectorKindGit
}
