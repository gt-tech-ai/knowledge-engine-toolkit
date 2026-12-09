// Package integration builds the integration families' backends from config: a
// TokenSource, ContentSource, Directory, Sink, Seeder, PermissionGraph or InstallStore
// (ARCHITECTURE.md#integration-contracts). Each family is a kinds table whose default
// is its zero-I/O stub (stub/); a provider adds its kind as a table row. The factories
// return undecorated backends: per-family client-tier decoration arrives with the
// provider manifest generator. A per-connector content source with its own Grant and
// Scope is built through connector's SourceBuilder instead.
package integration

import (
	"context"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/client"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/integration/stub"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
)

// Config selects one integration family's backend.
type Config struct {
	// Kind selects the backend; empty means client.KindStub.
	Kind client.Kind `yaml:"kind" mapstructure:"kind"`
}

// noDeps is the families' Deps: the stubs need no collaborators.
type noDeps struct{}

// stubKinds is the kinds table of family T, holding its stub as the default.
func stubKinds[T any](family string, backend T) client.Kinds[Config, noDeps, T] {
	return client.Kinds[Config, noDeps, T]{
		Family:  family,
		Default: client.KindStub,
		Backends: map[client.Kind]client.Backend[Config, noDeps, T]{
			client.KindStub: func(context.Context, Config, noDeps) (T, error) {
				return backend, nil
			},
		},
		Decorate:   nil,
		Options:    nil,
		AtMostOnce: nil,
	}
}

// NewTokenSource builds the TokenSource cfg.Kind selects; an unknown kind is
// CodeInvalidInput naming it and the known kinds.
func NewTokenSource(ctx context.Context, cfg Config) (interfaces.TokenSource, error) {
	return stubKinds[interfaces.TokenSource]("token_source", stub.TokenSource{}).
		New(ctx, cfg.Kind, cfg, noDeps{})
}

// NewContentSource builds the ContentSource cfg.Kind selects; an unknown kind is
// CodeInvalidInput naming it and the known kinds.
func NewContentSource(ctx context.Context, cfg Config) (interfaces.ContentSource, error) {
	return stubKinds[interfaces.ContentSource]("content_source", stub.ContentSource{}).
		New(ctx, cfg.Kind, cfg, noDeps{})
}

// NewDirectory builds the Directory cfg.Kind selects; an unknown kind is
// CodeInvalidInput naming it and the known kinds.
func NewDirectory(ctx context.Context, cfg Config) (interfaces.Directory, error) {
	return stubKinds[interfaces.Directory]("directory", stub.Directory{}).
		New(ctx, cfg.Kind, cfg, noDeps{})
}

// NewSink builds the Sink cfg.Kind selects; an unknown kind is CodeInvalidInput
// naming it and the known kinds.
func NewSink(ctx context.Context, cfg Config) (interfaces.Sink, error) {
	return stubKinds[interfaces.Sink]("sink", stub.Sink{}).
		New(ctx, cfg.Kind, cfg, noDeps{})
}

// NewSeeder builds the Seeder cfg.Kind selects; an unknown kind is CodeInvalidInput
// naming it and the known kinds.
func NewSeeder(ctx context.Context, cfg Config) (interfaces.Seeder, error) {
	return stubKinds[interfaces.Seeder]("seeder", stub.Seeder{}).
		New(ctx, cfg.Kind, cfg, noDeps{})
}

// NewPermissionGraph builds the PermissionGraph cfg.Kind selects; an unknown kind is
// CodeInvalidInput naming it and the known kinds.
func NewPermissionGraph(
	ctx context.Context,
	cfg Config,
) (interfaces.PermissionGraph, error) {
	return stubKinds[interfaces.PermissionGraph](
		"permission_graph",
		stub.PermissionGraph{},
	).
		New(ctx, cfg.Kind, cfg, noDeps{})
}

// NewInstallStore builds the InstallStore cfg.Kind selects; an unknown kind is
// CodeInvalidInput naming it and the known kinds.
func NewInstallStore(ctx context.Context, cfg Config) (interfaces.InstallStore, error) {
	return stubKinds[interfaces.InstallStore]("install_store", stub.InstallStore{}).
		New(ctx, cfg.Kind, cfg, noDeps{})
}
