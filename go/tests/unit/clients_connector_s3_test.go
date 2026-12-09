package unit_test

import (
	"context"
	"net/http"
	"testing"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/credentials/stscreds"
	"github.com/aws/aws-sdk-go-v2/service/sts"
	ststypes "github.com/aws/aws-sdk-go-v2/service/sts/types"
	"github.com/aws/smithy-go"
	smithyhttp "github.com/aws/smithy-go/transport/http"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector"
	connectorgit "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/git"
	connectors3 "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/s3"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/decorate"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

// stubBuilder returns an S3ClientBuilder that hands back sc and (optionally) passes the
// creds it was given to capture, so a test can assert the auth strategy actually
// produced a credentials provider.
func stubBuilder(
	storageClient interfaces.StorageClient,
	capture func(aws.CredentialsProvider),
) connectors3.ClientBuilder {
	return func(
		_ context.Context,
		creds aws.CredentialsProvider,
		_ string,
	) (interfaces.StorageClient, error) {
		if capture != nil {
			capture(creds)
		}

		return storageClient, nil
	}
}

// s3Cfg is an s3 SourceConfig over bucket "b", prefix "docs/", whose aws_assume_role
// grant uses method and carries both the access-key and the role material.
func s3Cfg(method string) interfaces.SourceConfig {
	return fixtures.Build(func(row *interfaces.SourceConfig) {
		row.Kind = interfaces.ConnectorKindS3
		row.Scope = connectors3.Scope{
			Bucket: textB,
			Prefix: textDocs,
			Region: textUsEast1,
		}
		row.Grant.Mode = types.GrantModeAWSAssumeRole
		row.Grant.AWS = &types.AWSGrant{
			AuthMethod:      types.AWSAuthMethod(method),
			RoleARN:         "arn:aws:iam::1:role/r",
			ExternalID:      "ext-1",
			AccessKeyID:     "AK",
			SecretAccessKey: types.NewSecret("SK"),
		}
	})
}

// newS3Source builds the s3 kind's source straight from cfg's Grant and its
// connectors3.Scope, bypassing the builder.
func newS3Source(
	ctx context.Context,
	cfg *interfaces.SourceConfig,
	stsClient stscreds.AssumeRoleAPIClient,
	build connectors3.ClientBuilder,
) (*connectors3.Source, error) {
	scope, ok := cfg.Scope.(connectors3.Scope)
	if !ok {
		return nil, apperr.New(apperr.CodeInvalidInput, "test config has no s3 scope")
	}

	return connectors3.NewSource(ctx, &cfg.Grant, &scope, stsClient, build)
}

// TestS3ConnectorSource_TestConnection tests the S3 ConnectorSource probe over a mocked
// StorageClient: it counts objects under the bucket/prefix and classifies failures.
//
// Why this test is important:
//   - TestConnection is the connector's reachability probe; it must reuse the shared
//     StorageClient (bounded ListObjectsPage) and return a TRUTHFUL coded error — a bad
//     bucket/credentials (client fault) is a configuration problem (InvalidInput), a
//     transport/service failure is transient (Unavailable) — so the caller shows the
//     right message and retries only what can succeed.
//
// What it tests:
//   - a successful bounded list returns the object count; a client-fault AWS API error →
//     CodeInvalidInput; a transport (non-API) error → CodeUnavailable.
func TestS3ConnectorSource_TestConnection(t *testing.T) {
	t.Parallel()

	ctx := context.Background()

	t.Run("counts objects under the prefix", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		storageClient := mocks.NewMockStorageClient(ctrl)
		storageClient.EXPECT().
			ListObjectsPage(gomock.Any(), textB, textDocs, gomock.Any()).
			Return([]interfaces.StorageObject{fixtures.Build(func(row *interfaces.StorageObject) {
				row.Key = textDocsA
			}), fixtures.Build(func(row *interfaces.StorageObject) {
				row.Key = textDocsB
			})}, nil)

		src, err := newS3Source(
			ctx,
			new(s3Cfg(textAccessKey)),
			nil,
			stubBuilder(storageClient, nil),
		)
		require.NoError(t, err)

		n, err := src.TestConnection(ctx)
		require.NoError(t, err)
		require.Equal(t, 2, n)
	})

	testS3ConnectorSourceTestConnectionClassifiesFailures(ctx, t)
}

// testS3ConnectorSourceTestConnectionClassifiesFailures continues
// TestS3ConnectorSource_TestConnection: classifies failures.
func testS3ConnectorSourceTestConnectionClassifiesFailures(
	ctx context.Context,
	t *testing.T,
) {
	t.Helper()

	t.Run("a client-fault API error → InvalidInput", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		storageClient := mocks.NewMockStorageClient(ctrl)
		storageClient.EXPECT().
			ListObjectsPage(gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any()).
			Return(nil, &smithy.GenericAPIError{
				Code:  textAccessdenied,
				Fault: smithy.FaultClient, Message: "",
			})

		src, _ := newS3Source(
			ctx,
			new(s3Cfg(textAccessKey)),
			nil,
			stubBuilder(storageClient, nil),
		)
		_, err := src.TestConnection(ctx)
		require.True(
			t,
			apperr.Is(err, apperr.CodeInvalidInput),
			"bad bucket/creds is the user's problem",
		)
	})

	t.Run("a transport error → Unavailable", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		currentStorageClient := mocks.NewMockStorageClient(ctrl)
		currentStorageClient.EXPECT().
			ListObjectsPage(gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any()).
			Return(nil, apperr.Sentinel("dial tcp: connection refused"))

		src, _ := newS3Source(
			ctx,
			new(s3Cfg(textAccessKey)),
			nil,
			stubBuilder(currentStorageClient, nil),
		)
		_, err := src.TestConnection(ctx)
		require.True(
			t,
			apperr.Is(err, apperr.CodeUnavailable),
			"a transport failure is transient",
		)
	})
}

// TestS3ConnectorSource_ListPage tests the streaming crawl a caller pages a large bucket
// with: it threads the caller's continuation token through, surfaces the resume token,
// and classifies a failure (transient vs terminal) so the caller can decide
// retry-vs-fail.
//
// Why this test is important:
//   - A caller crawls a million-object bucket through this seam and checkpoints the
//     returned token to crash-resume; if the token weren't passed through the crawl would
//     re-list from the start (infinite loop / double work), and a mis-classified error
//     would either retry a permanent failure forever or give up on a transient one
//     mid-crawl.
//
// What it tests:
//   - the caller's token reaches the StorageClient and the resume token is returned; a
//     client-fault AWS error → CodeInvalidInput (terminal); a transport error →
//     CodeUnavailable (transient).
func TestS3ConnectorSource_ListPage(t *testing.T) {
	t.Parallel()

	ctx := context.Background()

	t.Run("streams a page and returns the resume token", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		storageClient := mocks.NewMockStorageClient(ctrl)
		storageClient.EXPECT().
			ListObjectsPageToken(gomock.Any(), textB, textDocs, "tok1", 1000).
			Return([]interfaces.StorageObject{fixtures.Build(func(row *interfaces.StorageObject) {
				row.Key = textDocsA
			})}, "tok2", nil)

		src, err := newS3Source(
			ctx,
			new(s3Cfg(textAccessKey)),
			nil,
			stubBuilder(storageClient, nil),
		)
		require.NoError(t, err)

		objs, next, err := src.ListPage(ctx, "tok1", 1000)
		require.NoError(t, err)
		require.Len(t, objs, 1)
		require.Equal(t, "tok2", next, "the resume token is surfaced for checkpointing")
	})

	testS3ConnectorSourceListPageClassifiesFailures(ctx, t)
}

// testS3ConnectorSourceListPageClassifiesFailures continues
// TestS3ConnectorSource_ListPage: classifies failures.
func testS3ConnectorSourceListPageClassifiesFailures(ctx context.Context, t *testing.T) {
	t.Helper()

	t.Run("a client-fault API error → InvalidInput (terminal)", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		storageClient := mocks.NewMockStorageClient(ctrl)
		storageClient.EXPECT().
			ListObjectsPageToken(
				gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any(),
			).
			Return(
				nil, "", &smithy.GenericAPIError{
					Code:  "NoSuchBucket",
					Fault: smithy.FaultClient, Message: "",
				},
			)

		src, _ := newS3Source(
			ctx,
			new(s3Cfg(textAccessKey)),
			nil,
			stubBuilder(storageClient, nil),
		)
		_, _, err := src.ListPage(ctx, "", 1000)
		require.True(t, apperr.Is(err, apperr.CodeInvalidInput))
	})

	t.Run("a transport error → Unavailable (transient)", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		currentStorageClient := mocks.NewMockStorageClient(ctrl)
		currentStorageClient.EXPECT().
			ListObjectsPageToken(
				gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any(),
			).
			Return(nil, "", apperr.Sentinel("dial tcp: connection refused"))

		src, _ := newS3Source(
			ctx,
			new(s3Cfg(textAccessKey)),
			nil,
			stubBuilder(currentStorageClient, nil),
		)
		_, _, err := src.ListPage(ctx, "", 1000)
		require.True(t, apperr.Is(err, apperr.CodeUnavailable))
	})
}

// TestS3ConnectorSource_AuthSelection tests the credential-strategy selection: an unknown
// method fails loud, and each known method yields a credentials provider handed to the
// client builder.
//
// Why this test is important:
//   - The auth strategy is the S3-specific seam (STS AssumeRole vs static key); a wrong
//     or silent selection would sign requests with the wrong (or no) credentials, and an
//     unknown method must fail at build time, not as a cryptic S3 error later.
//
// What it tests:
//   - an unknown auth_method → CodeInvalidInput at NewSource; access_key and iam_role
//     each produce a non-nil credentials provider passed to the injected builder, and the
//     access_key provider signs with the configured key id and secret (not a neighbouring
//     field such as the external id).
func TestS3ConnectorSource_AuthSelection(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	ctrl := gomock.NewController(t)
	storageClient := mocks.NewMockStorageClient(ctrl)

	_, err := newS3Source(
		ctx,
		new(s3Cfg(textBogus)),
		nil,
		stubBuilder(storageClient, nil),
	)
	require.True(
		t,
		apperr.Is(err, apperr.CodeInvalidInput),
		"unknown auth method fails loud",
	)

	for _, method := range []string{textAccessKey, textIamRole} {
		var captured aws.CredentialsProvider

		_, opErr := newS3Source(
			ctx,
			new(s3Cfg(method)),
			mocks.NewMockAssumeRoleAPIClient(ctrl),
			stubBuilder(storageClient, func(c aws.CredentialsProvider) { captured = c }),
		)
		require.NoError(t, opErr, method)
		require.NotNil(
			t,
			captured,
			"the %s strategy yields a credentials provider",
			method,
		)
	}

	var static aws.CredentialsProvider

	_, err = newS3Source(
		ctx,
		new(s3Cfg(textAccessKey)),
		nil,
		stubBuilder(storageClient, func(c aws.CredentialsProvider) { static = c }),
	)
	require.NoError(t, err)

	creds, err := static.Retrieve(ctx)
	require.NoError(t, err)
	require.Equal(t, "AK", creds.AccessKeyID)
	require.Equal(t, "SK", creds.SecretAccessKey)
}

// TestS3ConnectorSource_RejectsInvalidAuthConfig tests that NewSource (and the connector
// builder) refuse an auth config that cannot work, at build time and with
// CodeInvalidInput.
//
// Why this test is important:
//   - A config that cannot authenticate would otherwise build cleanly and fail later
//     inside the first S3 call — a nil STS client panics during credential retrieval, and
//     an empty role ARN or a malformed external id comes back from STS as an error that
//     looks like an outage. Failing at build names the bad field and never reaches AWS.
//
// What it tests:
//   - iam_role: an empty role ARN, a nil STS client, and an external id that is empty,
//     whitespace-only, too short, or outside AWS's allowed characters each fail NewSource
//     with CodeInvalidInput.
//   - access_key: an empty key id or secret fails NewSource with CodeInvalidInput.
//   - connector.NewSourceBuilder's Build surfaces the same refusal for an iam_role config
//     without an external id.
func TestS3ConnectorSource_RejectsInvalidAuthConfig(t *testing.T) {
	t.Parallel()

	ctx := context.Background()

	cases := s3InvalidAuthConfigTable()
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()

			testS3ConnectorSourceRejectsInvalidAuthConfigCase(ctx, t, tc)
		})
	}

	t.Run("the connector builder surfaces the refusal", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		cfg := s3Cfg(textIamRole)

		cfg.Grant.AWS.ExternalID = ""

		builder := connector.NewSourceBuilder(
			stdx.Zero[connector.Config](),
			connector.Deps{
				BuildS3Client: stubBuilder(mocks.NewMockStorageClient(ctrl), nil),
				STS:           mocks.NewMockAssumeRoleAPIClient(ctrl),
				Decorations:   decorate.Decorations{},
				GitHub:        nil,
				Git:           nil,
			},
		)
		_, err := builder.Build(ctx, &cfg)
		require.True(t, apperr.Is(err, apperr.CodeInvalidInput), textVLowerAlt, err)
	})
}

// testS3ConnectorSourceRejectsInvalidAuthConfigCase is the body of a closure in
// TestS3ConnectorSource_RejectsInvalidAuthConfig.
func testS3ConnectorSourceRejectsInvalidAuthConfigCase(
	ctx context.Context, t *testing.T, testCase s3InvalidAuthConfigRow,
) {
	t.Helper()

	ctrl := gomock.NewController(t)
	cfg := s3Cfg(testCase.method)

	if testCase.mutate != nil {
		testCase.mutate(&cfg)
	}

	var stsClient stscreds.AssumeRoleAPIClient

	if !testCase.nilSTS {
		stsClient = mocks.NewMockAssumeRoleAPIClient(
			ctrl,
		) // no EXPECT: STS is never called
	}

	_, err := newS3Source(
		ctx,
		&cfg,
		stsClient,
		stubBuilder(mocks.NewMockStorageClient(ctrl), nil),
	)
	require.True(
		t,
		apperr.Is(err, apperr.CodeInvalidInput),
		"%s: %v",
		testCase.name,
		err,
	)
}

// s3InvalidAuthConfigRow is one row of s3InvalidAuthConfigTable.
type s3InvalidAuthConfigRow struct {
	mutate func(*interfaces.SourceConfig)
	name   string
	method string
	nilSTS bool
}

// s3InvalidAuthConfigTable builds the table
// TestS3ConnectorSource_RejectsInvalidAuthConfig runs.
func s3InvalidAuthConfigTable() []s3InvalidAuthConfigRow {
	return []s3InvalidAuthConfigRow{
		{
			name:   "iam_role empty role ARN",
			method: textIamRole,
			mutate: func(c *interfaces.SourceConfig) {
				c.Grant.AWS.RoleARN = ""
			},
			nilSTS: false,
		},
		{name: "iam_role nil STS client", method: textIamRole, nilSTS: true, mutate: nil},
		{
			name:   "iam_role empty external id",
			method: textIamRole,
			mutate: func(c *interfaces.SourceConfig) {
				c.Grant.AWS.ExternalID = ""
			},
			nilSTS: false,
		},
		{
			name:   "iam_role whitespace external id",
			method: textIamRole,
			mutate: func(c *interfaces.SourceConfig) {
				c.Grant.AWS.ExternalID = textSpaceSpaceSpace
			},
			nilSTS: false,
		},
		{
			name:   "iam_role one-char external id",
			method: textIamRole,
			mutate: func(c *interfaces.SourceConfig) {
				c.Grant.AWS.ExternalID = textX
			},
			nilSTS: false,
		},
		{
			name:   "iam_role external id with a space",
			method: textIamRole,
			mutate: func(c *interfaces.SourceConfig) {
				c.Grant.AWS.ExternalID = "tenant 42"
			},
			nilSTS: false,
		},
		{
			name:   "access_key empty key id",
			method: textAccessKey,
			mutate: func(c *interfaces.SourceConfig) {
				c.Grant.AWS.AccessKeyID = ""
			},
			nilSTS: false,
		},
		{
			name:   "access_key empty secret",
			method: textAccessKey,
			mutate: func(c *interfaces.SourceConfig) {
				c.Grant.AWS.SecretAccessKey = types.NewSecret("")
			},
			nilSTS: false,
		},
	}
}

// TestS3ConnectorSource_ClassifiesCredentialAndAPIFailures tests how TestConnection
// classifies the two failure shapes the AWS SDK produces without a client fault: a
// credential-retrieval failure inside the first S3 call, and an unmodeled S3 error that
// only its HTTP status identifies.
//
// Why this test is important:
//   - The SDK resolves credentials lazily inside the S3 call, and STS's AccessDenied (a
//     wrong external id, or another tenant's role ARN) is unmodeled, so it reaches the
//     classifier with an unknown fault. Reported as "unreachable", a permanent
//     credentials problem is retried forever and the caller sees a misleading message.
//   - S3's own AccessDenied / InvalidAccessKeyId are unmodeled too; only the 4xx status
//     marks them as configuration errors, while 429 throttling must stay transient.
//
// What it tests:
//   - An STS AccessDenied during credential retrieval → CodeInvalidInput.
//   - A caller deadline during credential retrieval → CodeUnavailable (not a credentials
//     problem).
//   - An unmodeled 403 API error → CodeInvalidInput; an unmodeled 429 or 503 →
//     CodeUnavailable.
func TestS3ConnectorSource_ClassifiesCredentialAndAPIFailures(t *testing.T) {
	t.Parallel()

	ctx := context.Background()

	// listViaCredentials mimics the SDK: the S3 call retrieves the credentials first, and
	// a failure comes back wrapped in the S3 operation error, which the storage client
	// wraps again.
	listViaCredentials := func(captured *aws.CredentialsProvider) func(
		context.Context, string, string, int,
	) ([]interfaces.StorageObject, error) {
		return func(
			ctx context.Context,
			_,
			_ string,
			_ int,
		) ([]interfaces.StorageObject, error) {
			_, err := (*captured).Retrieve(ctx)
			require.Error(t, err)

			opErr := &smithy.OperationError{
				ServiceID:     "S3",
				OperationName: "ListObjectsV2",
				Err:           err,
			}

			return nil, apperr.Wrap(opErr, apperr.CodeInternal, "s3 list b/docs/")
		}
	}

	credCases := s3APIFailureTable()

	testS3ConnectorSourceClassifiesCredentialAndAPIFailuresRunsCase(
		ctx, t, listViaCredentials, credCases,
	)
}

// testS3ConnectorSourceClassifiesCredentialAndAPIFailuresRunsCase continues
// TestS3ConnectorSource_ClassifiesCredentialAndAPIFailures: runs case.
func testS3ConnectorSourceClassifiesCredentialAndAPIFailuresRunsCase(
	ctx context.Context,
	t *testing.T,
	listViaCredentials func(captured *aws.CredentialsProvider) func(context.Context,
		string, string, int) ([]interfaces.StorageObject, error),
	credCases []s3APIFailureRow,
) {
	t.Helper()

	for _, testCase := range credCases {
		t.Run(testCase.name, func(t *testing.T) {
			t.Parallel()

			ctrl := gomock.NewController(t)
			stsClient := mocks.NewMockAssumeRoleAPIClient(ctrl)
			stsClient.EXPECT().
				AssumeRole(gomock.Any(), gomock.Any(), gomock.Any()).
				Return(nil, testCase.stsErr)

			var captured aws.CredentialsProvider

			storageClient := mocks.NewMockStorageClient(ctrl)
			storageClient.EXPECT().
				ListObjectsPage(gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any()).
				DoAndReturn(listViaCredentials(&captured))

			src, err := newS3Source(
				ctx,
				new(s3Cfg(textIamRole)),
				stsClient,
				stubBuilder(
					storageClient,
					func(c aws.CredentialsProvider) { captured = c },
				),
			)
			require.NoError(t, err)

			_, err = src.TestConnection(ctx)
			require.Equal(t, testCase.want, apperr.Code(err), textVLowerAlt, err)
		})
	}

	testS3ConnectorSourceClassifiesStatusFailures(ctx, t)
}

// s3APIFailureRow is one row of s3APIFailureTable.
type s3APIFailureRow struct {
	stsErr error
	name   string
	want   apperr.ErrorCode
}

// s3APIFailureTable builds the table
// TestS3ConnectorSource_ClassifiesCredentialAndAPIFailures runs.
func s3APIFailureTable() []s3APIFailureRow {
	return []s3APIFailureRow{
		{
			name: "STS AccessDenied → InvalidInput",
			stsErr: &smithy.GenericAPIError{
				Code:    textAccessdenied,
				Message: "not authorized to assume",
				Fault:   0,
			},
			want: apperr.CodeInvalidInput,
		},
		{
			name: "caller deadline → Unavailable",
			stsErr: &smithy.OperationError{
				ServiceID:     "STS",
				OperationName: "AssumeRole",
				Err:           context.DeadlineExceeded,
			},
			want: apperr.CodeUnavailable,
		},
	}
}

// testS3ConnectorSourceClassifiesStatusFailures continues
// TestS3ConnectorSource_ClassifiesCredentialAndAPIFailures.
func testS3ConnectorSourceClassifiesStatusFailures(
	ctx context.Context, t *testing.T,
) {
	t.Helper()

	statusCases := []struct {
		name   string
		want   apperr.ErrorCode
		status int
	}{
		{
			name:   "unmodeled 403 → InvalidInput",
			status: http.StatusForbidden,
			want:   apperr.CodeInvalidInput,
		},
		{
			name:   "unmodeled 429 → Unavailable",
			status: http.StatusTooManyRequests,
			want:   apperr.CodeUnavailable,
		},
		{
			name:   "unmodeled 503 → Unavailable",
			status: http.StatusServiceUnavailable,
			want:   apperr.CodeUnavailable,
		},
	}
	for _, testCase := range statusCases {
		t.Run(testCase.name, func(t *testing.T) {
			t.Parallel()

			ctrl := gomock.NewController(t)
			storageClient := mocks.NewMockStorageClient(ctrl)

			var denied http.Response

			denied.StatusCode = testCase.status

			apiErr := &smithyhttp.ResponseError{
				Response: &smithyhttp.Response{Response: &denied},
				Err: &smithy.GenericAPIError{
					Code:    textAccessdenied,
					Message: "",
					Fault:   0,
				}, // Fault unset, as S3 deserializes it
			}
			storageClient.EXPECT().
				ListObjectsPage(gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any()).
				Return(nil, apperr.Wrap(apiErr, apperr.CodeInternal, "s3 list b/docs/"))

			src, err := newS3Source(
				ctx,
				new(s3Cfg(textAccessKey)),
				nil,
				stubBuilder(storageClient, nil),
			)
			require.NoError(t, err)

			_, err = src.TestConnection(ctx)
			require.Equal(t, testCase.want, apperr.Code(err), textVLowerAlt, err)
		})
	}
}

// TestConnectorSourceBuilder_RefusesMisfitConfig tests that the builder refuses a
// SourceConfig whose Scope or Grant does not fit its kind.
//
// Why this test is important:
//   - Scope is an open interface and Grant carries per-mode material, so a consumer can
//     hand the s3 kind a git scope or a grant without AWS material. Building anyway
//     would list the wrong thing or fail later inside AWS with a misleading error.
//
// What it tests:
//   - an s3 kind with a git scope fails CodeInvalidInput naming both kinds; with no
//     scope it fails CodeInvalidInput naming the s3 scope type; an unknown kind with an
//     s3 scope fails as an unknown kind, not a scope mismatch; with a grant that has
//     no AWS material it fails CodeInvalidInput — all before any storage client is
//     built.
func TestConnectorSourceBuilder_RefusesMisfitConfig(t *testing.T) {
	t.Parallel()

	builder := connector.NewSourceBuilder(
		stdx.Zero[connector.Config](),
		fixtures.Build(func(d *connector.Deps) {
			d.BuildS3Client = stubBuilder(nil, nil)
		}),
	)

	for name, testCase := range map[string]struct {
		mutate func(*interfaces.SourceConfig)
		want   []string
	}{
		"scope of another kind": {
			mutate: func(c *interfaces.SourceConfig) {
				c.Scope = fixtures.Build(func(*connectorgit.Scope) {})
			},
			want: []string{`"s3"`, `"git"`},
		},
		"no scope": {
			mutate: func(c *interfaces.SourceConfig) { c.Scope = nil },
			want:   []string{`"s3"`, "s3.Scope"},
		},
		"unknown kind with a scope": {
			mutate: func(c *interfaces.SourceConfig) { c.Kind = "bogus" },
			want:   []string{"want one of", `"bogus"`},
		},
		"no aws material": {
			mutate: func(c *interfaces.SourceConfig) { c.Grant.AWS = nil },
			want:   []string{"aws_assume_role"},
		},
	} {
		cfg := s3Cfg(textAccessKey)

		testCase.mutate(&cfg)

		_, err := builder.Build(context.Background(), &cfg)

		require.True(t, apperr.Is(err, apperr.CodeInvalidInput), "%s: %v", name, err)

		for _, part := range testCase.want {
			require.Contains(t, err.Error(), part, name)
		}
	}
}

// TestConnectorSourceBuilder_Build tests the factory: an unknown kind fails loud; the s3
// kind builds a decorated source that probes through the injected StorageClient.
//
// Why this test is important:
//   - The builder is the connector family's config-selected entry point; an unknown kind
//     must fail at build time (CodeInvalidInput), and the s3 kind must produce a working
//     ConnectorSource wired to the injected client builder + observability decorator — so
//     adding a kind is a config change, not an edit.
//
// What it tests:
//   - Build(kind="bogus") → CodeInvalidInput; Build(s3) → a source whose TestConnection
//     lists via the injected (mock) StorageClient and returns the count (the decorator
//     forwards with nil-obs deps).
func TestConnectorSourceBuilder_Build(t *testing.T) {
	t.Parallel()

	ctx := context.Background()

	t.Run("unknown kind fails loud", func(t *testing.T) {
		t.Parallel()

		b := connector.NewSourceBuilder(
			stdx.Zero[connector.Config](),
			stdx.Zero[connector.Deps](),
		)
		_, err := b.Build(
			ctx,
			fixtures.BuildRef(func(row *interfaces.SourceConfig) {
				row.Kind = textBogus
			}),
		)
		require.True(t, apperr.Is(err, apperr.CodeInvalidInput))
	})

	t.Run(
		"s3 kind builds a decorated source that probes via StorageClient",
		func(t *testing.T) {
			t.Parallel()

			ctrl := gomock.NewController(t)
			storageClient := mocks.NewMockStorageClient(ctrl)
			storageClient.EXPECT().
				ListObjectsPage(gomock.Any(), textB, textDocs, gomock.Any()).
				Return([]interfaces.StorageObject{fixtures.Build(func(row *interfaces.StorageObject) {
					row.Key = textDocsA
				})}, nil)

			builder := connector.NewSourceBuilder(
				stdx.Zero[connector.Config](),
				connector.Deps{
					BuildS3Client: stubBuilder(storageClient, nil),
					STS:           mocks.NewMockAssumeRoleAPIClient(ctrl),
					Decorations:   decorate.Decorations{},
					GitHub:        nil,
					Git:           nil,
				},
			)
			src, err := builder.Build(ctx, new(s3Cfg(textAccessKey)))
			require.NoError(t, err)

			n, err := src.TestConnection(ctx)
			require.NoError(t, err)
			require.Equal(t, 1, n)
		},
	)
}

// TestS3ConnectorSource_IAMRoleSendsExternalID tests that the iam_role strategy always
// assumes the connector's role with the connector's ExternalId.
//
// Why this test is important:
//   - Without an ExternalId, a tenant who registers another tenant's role ARN gets the
//     platform to assume it for them (the confused-deputy problem); the ExternalId in the
//     role's trust policy is what ties the role to the tenant that owns it. (Refusing to
//     build without one is covered by TestS3ConnectorSource_RejectsInvalidAuthConfig.)
//
// What it tests:
//   - Retrieving the iam_role credentials calls STS AssumeRole with the connector's
//     RoleArn and ExternalId and returns the assumed credentials.
func TestS3ConnectorSource_IAMRoleSendsExternalID(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	ctrl := gomock.NewController(t)
	storageClient := mocks.NewMockStorageClient(ctrl)
	stsClient := mocks.NewMockAssumeRoleAPIClient(ctrl)

	stsClient.EXPECT().
		AssumeRole(gomock.Any(), gomock.Any(), gomock.Any()).
		DoAndReturn(func(
			_ context.Context, in *sts.AssumeRoleInput, _ ...func(*sts.Options),
		) (*sts.AssumeRoleOutput, error) {
			require.Equal(t, "arn:aws:iam::1:role/r", aws.ToString(in.RoleArn))
			require.Equal(t, "ext-1", aws.ToString(in.ExternalId))

			return fixtures.BuildRef(func(row *sts.AssumeRoleOutput) {
				row.Credentials = &ststypes.Credentials{
					AccessKeyId:     aws.String("ASIA"),
					SecretAccessKey: aws.String(textSecret),
					SessionToken:    aws.String("token"),
					Expiration:      aws.Time(time.Now().Add(time.Hour)),
				}
			}), nil
		})

	var captured aws.CredentialsProvider

	_, err := newS3Source(
		ctx,
		new(s3Cfg(textIamRole)),
		stsClient,
		stubBuilder(storageClient, func(c aws.CredentialsProvider) { captured = c }),
	)
	require.NoError(t, err)

	creds, err := captured.Retrieve(ctx)
	require.NoError(t, err)
	require.Equal(t, "ASIA", creds.AccessKeyID)
}

const (
	// textIamRole is the literal "iam_role".
	textIamRole = "iam_role"
)
