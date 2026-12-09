// Package connector builds ConnectorSources for the connector family: S3 (a bucket
// listing), S3 Inventory (the bucket's inventory report), GitHub (a branch's tree, as a
// GitHub App installation) and Git (a mounted work tree, through the injected
// GitClient) now, a future kind added as a kinds-table entry +
// sibling package (ARCHITECTURE.md#the-one-idea). Unlike the other client families, a
// source is built per request, from the tenant's SourceConfig (its Kind, its Grant and
// the kind's own Scope, declared beside each backend), so NewSourceBuilder returns the
// SourceBuilder that runs the kinds table. AsContentSource presents any built source as
// an interfaces.ContentSource until each kind implements Changes. It imports only the
// storage INTERFACE — via the injected ClientBuilder — never go/clients/storage, so
// there is no lateral same-layer import.
package connector

import (
	"context"
	"fmt"
	"net/http"
	"time"

	"github.com/aws/aws-sdk-go-v2/credentials/stscreds"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/client"
	connectorgit "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/git"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/github"
	connectors3 "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/s3"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/s3inventory"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/decorate"
)

// KindS3 is the S3-compatible object-store connector.
const KindS3 = client.Kind(interfaces.ConnectorKindS3)

// KindS3Inventory reads an S3 bucket's objects from its S3 Inventory report.
const KindS3Inventory = client.Kind(interfaces.ConnectorKindS3Inventory)

// KindGitHub lists one branch of a GitHub repository as a GitHub App installation.
const KindGitHub = client.Kind(interfaces.ConnectorKindGitHub)

// KindGit lists a git work tree on a mounted filesystem through Deps.Git.
const KindGit = client.Kind(interfaces.ConnectorKindGit)

// Config names the sources the builder decorates.
type Config struct {
	// Name prefixes each source's client name ("<name>-<kind>") in decoration
	// overrides, metrics, spans and logs; empty uses "connector".
	Name string `yaml:"name" mapstructure:"name"`

	// GitHubBaseURL is the GitHub REST API root KindGitHub calls; empty means
	// github.DefaultBaseURL (set it for GitHub Enterprise Server).
	GitHubBaseURL string `yaml:"github_base_url" mapstructure:"github_base_url"`
}

// Deps carries the builder's runtime collaborators.
type Deps struct {
	// Decorations decorates each source from the decoration config
	// (decoration.clients).
	decorate.Decorations

	// BuildS3Client constructs a connector-scoped StorageClient; injected by the app
	// root so this package never imports go/clients/storage.
	BuildS3Client connectors3.ClientBuilder
	// STS is the AssumeRole client used only by the iam_role strategy, which refuses
	// to build without one.
	STS stscreds.AssumeRoleAPIClient

	// GitHub carries KindGitHub's collaborators; nil uses an http.Client and time.Now.
	GitHub *GitHubDeps

	// Git carries KindGit's collaborators; KindGit refuses to build without them.
	Git *GitDeps
}

// GitDeps carries KindGit's runtime collaborators.
type GitDeps struct {
	// Client lists the work tree; required.
	Client interfaces.GitClient
}

// GitHubDeps carries KindGitHub's runtime collaborators.
type GitHubDeps struct {
	// Doer sends the REST requests; nil uses an http.Client (each request is still
	// bounded by the backend's 30-second timeout).
	Doer interfaces.HTTPDoer

	// Now reads the clock for the App JWT and the token cache; nil uses time.Now.
	Now func() time.Time
}

// kinds maps each connector Kind to its ConnectorSource backend under the builder's
// cfg. It has no default: a SourceConfig with no kind is refused.
func kinds(
	cfg *Config,
) client.Kinds[interfaces.SourceConfig, Deps, interfaces.ConnectorSource] {
	return client.Kinds[interfaces.SourceConfig, Deps, interfaces.ConnectorSource]{
		Family:   "connector",
		Decorate: Decorate,
		Backends: map[client.Kind]client.Backend[
			interfaces.SourceConfig, Deps, interfaces.ConnectorSource,
		]{
			KindS3:          client.RefConfig(newS3),
			KindS3Inventory: client.RefConfig(newS3Inventory),
			KindGitHub: func(
				_ context.Context,
				src interfaces.SourceConfig,
				deps Deps,
			) (interfaces.ConnectorSource, error) {
				return newGitHub(cfg.GitHubBaseURL, &src, deps.GitHub)
			},
			KindGit: func(
				_ context.Context,
				src interfaces.SourceConfig,
				deps Deps,
			) (interfaces.ConnectorSource, error) {
				return newGit(&src, deps.Git)
			},
		},
		Options:    nil,
		Default:    "",
		AtMostOnce: nil,
	}
}

// builder is the connector SourceBuilder: it turns a SourceConfig into a decorated
// ConnectorSource through the kinds table.
type builder struct {
	// deps are the backends' collaborators.
	deps Deps
	// cfg tunes the client tier.
	cfg Config
}

// Ensure builder satisfies the SourceBuilder contract.
var _ interfaces.SourceBuilder = (*builder)(nil)

// NewSourceBuilder builds the SourceBuilder over cfg and deps.
func NewSourceBuilder(cfg Config, deps Deps) interfaces.SourceBuilder {
	return &builder{cfg: cfg, deps: deps}
}

// Build constructs the decorated ConnectorSource for src.Kind, named "<name>-<kind>";
// an unknown or empty kind, a missing Scope, or a Scope of another kind is
// CodeInvalidInput.
// src must not be nil.
func (b *builder) Build(
	ctx context.Context,
	src *interfaces.SourceConfig,
) (interfaces.ConnectorSource, error) {
	table := kinds(&b.cfg)

	// A known kind's Scope must be that kind's; an unknown kind is left to the table,
	// which names it and the known kinds.
	_, known := table.Backends[client.Kind(src.Kind)]
	if known && src.Scope != nil && src.Scope.ScopeKind() != src.Kind {
		return nil, apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
			"connector: kind %q needs a %q scope, got a %q scope",
			src.Kind, src.Kind, src.Scope.ScopeKind(),
		))
	}

	prefix := b.cfg.Name
	if prefix == "" {
		prefix = "connector"
	}

	return table.Build(
		ctx,
		client.Kind(src.Kind),
		*src,
		b.deps,
		b.deps.Decorations,
		prefix+"-"+string(src.Kind),
	)
}

// scopeOf returns src's Scope as the kind's own type S; a missing Scope, or one of
// another type, is CodeInvalidInput naming the kind.
func scopeOf[S interfaces.Scope](src *interfaces.SourceConfig) (S, error) {
	scope, ok := src.Scope.(S)
	if !ok {
		return scope, apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
			"connector: kind %q needs a %T scope, got %T", src.Kind, scope, src.Scope,
		))
	}

	return scope, nil
}

// newS3 builds the KindS3 source over src's Scope and aws_assume_role grant.
func newS3(
	ctx context.Context,
	src *interfaces.SourceConfig,
	deps Deps,
) (interfaces.ConnectorSource, error) {
	scope, err := scopeOf[connectors3.Scope](src)
	if err != nil {
		return nil, err
	}

	return connectors3.NewSource(ctx, &src.Grant, &scope, deps.STS, deps.BuildS3Client)
}

// newS3Inventory builds the KindS3Inventory source over src's Scope and
// aws_assume_role grant.
func newS3Inventory(
	ctx context.Context,
	src *interfaces.SourceConfig,
	deps Deps,
) (interfaces.ConnectorSource, error) {
	scope, err := scopeOf[s3inventory.Scope](src)
	if err != nil {
		return nil, err
	}

	return s3inventory.NewSource(ctx, &src.Grant, &scope, deps.STS, deps.BuildS3Client)
}

// gitHubInputs returns src's github Scope and its app_installation material; a
// missing Scope or a grant with no App material is CodeInvalidInput.
func gitHubInputs(src *interfaces.SourceConfig) (github.Scope, *types.AppGrant, error) {
	scope, err := scopeOf[github.Scope](src)
	if err != nil {
		return scope, nil, err
	}

	if src.Grant.App == nil {
		return scope, nil, apperr.New(
			apperr.CodeInvalidInput,
			"connector: github kind needs app_installation grant material",
		)
	}

	return scope, src.Grant.App, nil
}

// newGitHub builds the KindGitHub source for src at baseURL: the App installation's
// token source over src's app_installation grant, then the tree lister over its
// Scope's repository, branch and globs. A missing Scope or a grant with no App
// material is CodeInvalidInput.
func newGitHub(
	baseURL string,
	src *interfaces.SourceConfig,
	deps *GitHubDeps,
) (interfaces.ConnectorSource, error) {
	scope, app, err := gitHubInputs(src)
	if err != nil {
		return nil, err
	}

	var (
		doer interfaces.HTTPDoer = &http.Client{
			Transport: nil, CheckRedirect: nil, Jar: nil, Timeout: 0,
		}
		now = time.Now
	)

	if deps != nil && deps.Doer != nil {
		doer = deps.Doer
	}

	if deps != nil && deps.Now != nil {
		now = deps.Now
	}

	auth, err := github.NewAppAuth(github.AppAuthConfig{
		BaseURL:        baseURL,
		PrivateKeyPEM:  interfaces.Secret(app.PrivateKey.Reveal()),
		AppID:          app.AppID,
		InstallationID: app.InstallationID,
	}, doer, now)
	if err != nil {
		return nil, err
	}

	return github.NewSource(&github.Config{
		BaseURL:      baseURL,
		Owner:        scope.Owner,
		Repo:         scope.Repo,
		Branch:       scope.Branch,
		IncludeGlobs: scope.IncludeGlobs,
		ExcludeGlobs: scope.ExcludeGlobs,
	}, auth, doer)
}

// newGit builds the KindGit source for src's Scope (root and globs) over deps'
// GitClient; a missing Scope or no GitClient is CodeInvalidInput (an empty root is
// refused by the source).
func newGit(
	src *interfaces.SourceConfig,
	deps *GitDeps,
) (interfaces.ConnectorSource, error) {
	scope, err := scopeOf[connectorgit.Scope](src)
	if err != nil {
		return nil, err
	}

	if deps == nil || deps.Client == nil {
		return nil, apperr.New(
			apperr.CodeInvalidInput,
			"connector: git kind needs a GitClient",
		)
	}

	return connectorgit.NewSource(&connectorgit.Config{
		Root:         scope.Root,
		IncludeGlobs: scope.IncludeGlobs,
		ExcludeGlobs: scope.ExcludeGlobs,
	}, deps.Client)
}
