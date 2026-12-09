package unit_test

import (
	"context"
	"testing"

	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/client"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/integration"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
)

// integrationFactory builds one integration family from a config.
type integrationFactory = func(context.Context, integration.Config) (any, error)

// integrationFactories builds every integration family from cfg, keyed by family.
func integrationFactories() map[string]integrationFactory {
	return map[string]integrationFactory{
		"token_source": func(ctx context.Context, cfg integration.Config) (any, error) {
			return integration.NewTokenSource(ctx, cfg)
		},
		"content_source": func(ctx context.Context, cfg integration.Config) (any, error) {
			return integration.NewContentSource(ctx, cfg)
		},
		"directory": func(ctx context.Context, cfg integration.Config) (any, error) {
			return integration.NewDirectory(ctx, cfg)
		},
		"sink": func(ctx context.Context, cfg integration.Config) (any, error) {
			return integration.NewSink(ctx, cfg)
		},
		"seeder": func(ctx context.Context, cfg integration.Config) (any, error) {
			return integration.NewSeeder(ctx, cfg)
		},
		"permission_graph": func(ctx context.Context, cfg integration.Config) (any, error) {
			return integration.NewPermissionGraph(ctx, cfg)
		},
		"install_store": func(ctx context.Context, cfg integration.Config) (any, error) {
			return integration.NewInstallStore(ctx, cfg)
		},
	}
}

// TestIntegrationFactories tests that each integration family boots on its stub and
// refuses an unknown kind loudly.
//
// Why this test is important:
//   - A composition root must boot with zero infrastructure (the stub-first rule), and a
//     typo in a kind must fail at boot naming the kind, never fall back silently.
//
// What it tests:
//   - Each of the seven factories returns a non-nil backend for an empty and for the
//     "stub" kind; "bogus" fails CodeInvalidInput with a message naming "bogus", the
//     family and the known "stub" kind.
func TestIntegrationFactories(t *testing.T) {
	t.Parallel()

	ctx := context.Background()

	for family, build := range integrationFactories() {
		for _, kind := range []client.Kind{"", client.KindStub} {
			backend, err := build(ctx, integration.Config{Kind: kind})
			require.NoError(t, err, family)
			require.NotNil(t, backend, family)
		}

		_, err := build(ctx, integration.Config{Kind: bogusClientKind})
		require.True(t, apperr.Is(err, apperr.CodeInvalidInput), "%s: %v", family, err)
		require.ErrorContains(t, err, string(bogusClientKind), family)
		require.ErrorContains(t, err, family, family)
		require.ErrorContains(t, err, string(client.KindStub), family)
	}
}

// TestIntegrationStubs_FailClosed tests what the stub backends do: no I/O, and nothing
// that grants access or invents a credential.
//
// Why this test is important:
//   - A stub is shipped production code selected by config. A stub that answered "yes"
//     to a permission check or handed out a token would widen access or fake a grant
//     in a deployment that forgot to configure the real kind.
//
// What it tests:
//   - token source: CodeNotFound; content source: an empty page echoing the cursor with
//     no more to read, CodeNotFound on Fetch and Permissions, 0 reachable items;
//     directory: an empty page; sink: an empty delivery; seeder: no-ops; permission
//     graph: Check false, Expand empty, Apply accepted; install store: CodeNotFound on
//     Get and SetStatus, an empty List.
func TestIntegrationStubs_FailClosed(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	stub := integration.Config{Kind: client.KindStub}

	tokens, err := integration.NewTokenSource(ctx, stub)
	require.NoError(t, err)

	_, err = tokens.Token(ctx, fixtures.Build(func(*types.Grant) {}))
	require.True(t, apperr.Is(err, apperr.CodeNotFound), err)

	testStubContentSource(ctx, t)

	directory, err := integration.NewDirectory(ctx, stub)
	require.NoError(t, err)

	dirPage, err := directory.Principals(ctx, "c-1", 0)
	require.NoError(t, err)
	require.Empty(t, dirPage.Principals)
	require.False(t, dirPage.HasMore)

	sink, err := integration.NewSink(ctx, stub)
	require.NoError(t, err)

	delivery, err := sink.Deliver(
		ctx,
		fixtures.Build(func(a *types.Action) { a.Name = "post_message" }),
	)
	require.NoError(t, err)
	require.Empty(t, delivery.Ref)

	seeder, err := integration.NewSeeder(ctx, stub)
	require.NoError(t, err)
	require.NoError(t, seeder.Seed(ctx, "ns", fixtures.Build(func(*types.FixtureSet) {})))
	require.NoError(t, seeder.Reset(ctx, "ns"))

	testStubPermissionGraph(ctx, t)
	testStubInstallStore(ctx, t)
}

// testStubContentSource continues TestIntegrationStubs_FailClosed: the content source.
func testStubContentSource(ctx context.Context, t *testing.T) {
	t.Helper()

	source, err := integration.NewContentSource(ctx, integration.Config{Kind: ""})
	require.NoError(t, err)

	page, err := source.Changes(ctx, "c-7", 0)
	require.NoError(t, err)
	require.Empty(t, page.Changes)
	require.Equal(t, types.Cursor("c-7"), page.NextCursor)
	require.False(t, page.HasMore)

	_, err = source.Fetch(ctx, integrationDocRef)
	require.True(t, apperr.Is(err, apperr.CodeNotFound), err)

	_, err = source.Permissions(ctx, integrationDocRef)
	require.True(t, apperr.Is(err, apperr.CodeNotFound), err)

	n, err := source.TestConnection(ctx)
	require.NoError(t, err)
	require.Zero(t, n)
}

// testStubPermissionGraph continues TestIntegrationStubs_FailClosed: the permission
// graph.
func testStubPermissionGraph(ctx context.Context, t *testing.T) {
	t.Helper()

	graph, err := integration.NewPermissionGraph(ctx, integration.Config{Kind: ""})
	require.NoError(t, err)

	user := types.Principal{
		Provider: textGraph,
		Kind:     types.PrincipalUser,
		ID:       "u-1",
		Name:     "",
		Email:    "",
	}
	tuple := types.Tuple{
		Subject:  user,
		Object:   string(integrationDocRef),
		Relation: "viewer",
	}

	require.NoError(t, graph.Apply(ctx, []types.Tuple{tuple}, nil))

	groups, err := graph.Expand(ctx, user)
	require.NoError(t, err)
	require.Empty(t, groups)

	allowed, err := graph.Check(ctx, integrationDocRef, []types.Principal{user})
	require.NoError(t, err)
	require.False(t, allowed)
}

// testStubInstallStore continues TestIntegrationStubs_FailClosed: the install store.
func testStubInstallStore(ctx context.Context, t *testing.T) {
	t.Helper()

	store, err := integration.NewInstallStore(ctx, integration.Config{Kind: ""})
	require.NoError(t, err)

	_, err = store.Get(ctx, "install-1")
	require.True(t, apperr.Is(err, apperr.CodeNotFound), err)

	require.True(t, apperr.Is(
		store.SetStatus(ctx, "install-1", types.GrantRevoked), apperr.CodeNotFound,
	))

	installs, err := store.List(ctx, textOrg1)
	require.NoError(t, err)
	require.Empty(t, installs)
}
