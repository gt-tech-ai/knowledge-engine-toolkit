package unit_test

import (
	"encoding/json"
	"fmt"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	connectorgit "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/git"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/github"
	connectors3 "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/s3"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/s3inventory"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

// TestIntegrationSeams_MocksSatisfyContracts tests that the generated mocks for the
// integration contracts satisfy them.
//
// Why this test is important:
//   - The integration contracts are the dependency-free seams every provider, the sync
//     engine and retrieval share; their generated mocks must stay in lockstep with them
//     so a consumer can be unit-tested against the mock.
//
// What it tests:
//   - The mockgen-generated mocks of TokenSource, ContentSource, Directory, Sink, Seeder,
//     PermissionGraph, InstallStore and ConnectionTester are assignable to their core
//     interfaces and construct without panic.
func TestIntegrationSeams_MocksSatisfyContracts(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)

	seams := []any{
		interfaces.TokenSource(mocks.NewMockTokenSource(ctrl)),
		interfaces.ContentSource(mocks.NewMockContentSource(ctrl)),
		interfaces.Directory(mocks.NewMockDirectory(ctrl)),
		interfaces.Sink(mocks.NewMockSink(ctrl)),
		interfaces.Seeder(mocks.NewMockSeeder(ctrl)),
		interfaces.PermissionGraph(mocks.NewMockPermissionGraph(ctrl)),
		interfaces.InstallStore(mocks.NewMockInstallStore(ctrl)),
		interfaces.ConnectionTester(mocks.NewMockConnectionTester(ctrl)),
	}

	for _, seam := range seams {
		require.NotNil(t, seam)
	}
}

// TestScopeKinds tests that each connector kind's Scope names that kind.
//
// Why this test is important:
//   - The connector builder refuses a SourceConfig whose Scope belongs to another kind;
//     a Scope naming the wrong kind would make its own kind unbuildable, or let one
//     kind's backend read another kind's selection.
//
// What it tests:
//   - s3, s3_inventory, github and git Scope values report their kind constants.
func TestScopeKinds(t *testing.T) {
	t.Parallel()

	want := map[interfaces.ConnectorKind]interfaces.Scope{
		interfaces.ConnectorKindS3: connectors3.Scope{
			Bucket: "",
			Prefix: "",
			Region: "",
		},
		interfaces.ConnectorKindS3Inventory: stdx.Zero[s3inventory.Scope](),
		interfaces.ConnectorKindGitHub:      stdx.Zero[github.Scope](),
		interfaces.ConnectorKindGit:         stdx.Zero[connectorgit.Scope](),
	}

	for kind, scope := range want {
		require.Equal(t, kind, scope.ScopeKind())
	}
}

const (
	// integrationDocRef is the item the change-page tests upsert and re-stamp.
	integrationDocRef types.ItemRef = "drive/doc-1"

	// textGraph is the provider the integration tests' principals belong to.
	textGraph = "graph"

	// integrationItemSize is the sample item's body size.
	integrationItemSize = 42

	// integrationModifiedUnix is when the sample items last changed
	// (2026-12-09T10:00:00Z), in Unix seconds.
	integrationModifiedUnix = 1796810400
)

// integrationModified is when the sample items last changed, in UTC.
func integrationModified() time.Time {
	return time.Unix(integrationModifiedUnix, 0).UTC()
}

// renderings returns value's JSON encoding first, then value and pointer formatted
// under every fmt verb a secret must stay masked under.
func renderings(t *testing.T, value, pointer any) []string {
	t.Helper()

	encoded, err := json.Marshal(value)
	require.NoError(t, err)

	verbs := []string{"%v", "%+v", "%s", "%#v"}
	out := make([]string, 0, 1+2*len(verbs))

	out = append(out, string(encoded))

	for _, verb := range verbs {
		out = append(out, fmt.Sprintf(verb, value), fmt.Sprintf(verb, pointer))
	}

	return out
}

// samplePage is a change page holding every change kind: an upsert carrying its version
// and ACL, a delete, and an ACL-only change, plus a cursor to resume from.
func samplePage() types.ChangePage {
	acl := types.ACL{Principals: []types.Principal{
		{
			Provider: textGraph,
			Kind:     types.PrincipalUser,
			ID:       "u-1",
			Name:     "Ada",
			Email:    "ada@example.com",
		},
		{Provider: textGraph, Kind: types.PrincipalLink, ID: "", Name: "", Email: ""},
	}}

	return types.ChangePage{
		Changes: []types.Change{
			{
				Kind: types.ChangeUpsert,
				Ref:  integrationDocRef,
				Item: &types.Item{
					Ref:         integrationDocRef,
					Name:        "Plan.docx",
					ContentType: "application/msword",
					Version:     "v7",
					Revision:    "",
					Size:        integrationItemSize,
					Modified:    integrationModified(),
				},
				ACL: &acl,
			},
			{Kind: types.ChangeDelete, Ref: "drive/doc-2", Item: nil, ACL: nil},
			{Kind: types.ChangeACL, Ref: integrationDocRef, Item: nil, ACL: &acl},
		},
		NextCursor: "delta-token-3",
		HasMore:    true,
	}
}

// TestChangePage_RoundTrip tests that a change page survives JSON encoding unchanged.
//
// Why this test is important:
//   - A sync persists and ships change pages between processes; losing a change kind,
//     an item's version, its ACL or the cursor would make the engine miss a delete,
//     re-embed needlessly, widen access, or restart a crawl.
//
// What it tests:
//   - A page with an upsert (version and ACL), a delete, an ACL-only change and a next
//     cursor decodes back equal to the original.
func TestChangePage_RoundTrip(t *testing.T) {
	t.Parallel()

	page := samplePage()

	encoded, err := json.Marshal(page)
	require.NoError(t, err)

	var decoded types.ChangePage

	require.NoError(t, json.Unmarshal(encoded, &decoded))
	require.Equal(t, page, decoded)
}

// TestACL_NilStaysDistinctFromEmpty tests that an unknown ACL never decodes as an empty
// one, or the reverse.
//
// Why this test is important:
//   - A nil ACL means "not provided: resolve it, and fail closed until then"; an empty
//     ACL means "nobody". Confusing them after a round trip would either hide an item
//     forever or skip the permission lookup that makes it visible to the right people.
//
// What it tests:
//   - An upsert with a nil ACL decodes with a nil ACL; one with an empty ACL decodes
//     with a non-nil ACL holding no principals.
func TestACL_NilStaysDistinctFromEmpty(t *testing.T) {
	t.Parallel()

	for _, acl := range []*types.ACL{nil, {Principals: nil}} {
		change := types.Change{
			Kind: types.ChangeUpsert,
			Ref:  integrationDocRef,
			Item: nil,
			ACL:  acl,
		}

		encoded, err := json.Marshal(change)
		require.NoError(t, err)

		var decoded types.Change

		require.NoError(t, json.Unmarshal(encoded, &decoded))

		if acl == nil {
			require.Nil(t, decoded.ACL)

			continue
		}

		require.NotNil(t, decoded.ACL)
		require.Empty(t, decoded.ACL.Principals)
	}
}

// TestGrant_RedactsSecrets tests that formatting or marshaling a Grant never emits its
// inline credentials.
//
// Why this test is important:
//   - A grant's AWS secret key and GitHub App private key are already-decrypted
//     credentials. A grant printed in an error, a log line, a %#v dump or a JSON
//     document must not leak them.
//
// What it tests:
//   - %v, %+v, %s and %#v of a Grant (value and pointer) and its JSON encoding contain
//     neither secret and still show the non-secret fields.
func TestGrant_RedactsSecrets(t *testing.T) {
	t.Parallel()

	grant := types.Grant{
		ID:        "install-1",
		Org:       textOrg1,
		Provider:  "github",
		Account:   textAcme,
		Mode:      types.GrantModeAppInstallation,
		Status:    types.GrantActive,
		Scopes:    []string{"contents:read"},
		InstallID: "",
		AWS: &types.AWSGrant{
			AuthMethod:      types.AWSAuthAccessKey,
			RoleARN:         "",
			ExternalID:      "",
			AccessKeyID:     "AKIAEXAMPLE",
			SecretAccessKey: types.NewSecret("aws-secret-value"),
		},
		App: &types.AppGrant{
			AppID:          ghAppID,
			InstallationID: ghInstallationID,
			PrivateKey:     types.NewSecret("app-key-value"),
		},
	}

	outputs := renderings(t, grant, &grant)

	for _, out := range outputs {
		require.NotContains(t, out, "aws-secret-value")
		require.NotContains(t, out, "app-key-value")
		require.Contains(t, out, textAcme)
	}

	require.Contains(t, outputs[0], "AKIAEXAMPLE", "the JSON keeps the key id")
}
