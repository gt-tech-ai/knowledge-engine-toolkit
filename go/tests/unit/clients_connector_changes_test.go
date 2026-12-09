package unit_test

import (
	"context"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

const (
	// changesListPageLimit is the page size the adapter tests pass through.
	changesListPageLimit = 2

	// changesReachable is the object count the wrapped probe reports.
	changesReachable = 5
)

const (
	// textETag1 is the first listed object's quoted ETag.
	textETag1 = `"e1"`

	// textETag2 is the second listed object's quoted ETag.
	textETag2 = `"e2"`
)

// TestChangesAdapter tests that AsContentSource presents a ConnectorSource's ListPage
// as Changes.
//
// Why this test is important:
//   - The existing kinds only list; the sync engine moves to Changes before they are
//     rewritten. The adapter must keep their crawl exactly as it is: same token, same
//     objects, same failure codes, and no invented permissions.
//
// What it tests:
//   - The cursor and limit reach ListPage verbatim; each object becomes an upsert
//     whose item carries the key, ETag as version, revision, size, content type and
//     parsed time, with no ACL; a next token is the next cursor with HasMore true, and
//     the last page has an empty cursor and HasMore false.
func TestChangesAdapter(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	ctrl := gomock.NewController(t)
	listing := mocks.NewMockConnectorSource(ctrl)
	modified := integrationModified()

	gomock.InOrder(
		listing.EXPECT().ListPage(gomock.Any(), "t1", changesListPageLimit).Return(
			[]interfaces.StorageObject{
				{
					Key: textDocsA, ContentType: "text/plain", ETag: textETag1,
					Revision: "r1", Size: 3, LastModified: modified.Format(time.RFC3339),
				},
				{
					Key: textDocsB, ContentType: "", ETag: textETag2,
					Revision: "", Size: 4, LastModified: "",
				},
			}, "t2", nil,
		),
		listing.EXPECT().ListPage(gomock.Any(), "t2", changesListPageLimit).
			Return(nil, "", nil),
	)

	source := connector.AsContentSource(listing)

	page, err := source.Changes(ctx, "t1", changesListPageLimit)
	require.NoError(t, err)
	require.Equal(t, types.ChangePage{
		Changes: []types.Change{
			{Kind: types.ChangeUpsert, Ref: textDocsA, ACL: nil, Item: &types.Item{
				Ref:         textDocsA,
				Name:        textDocsA,
				ContentType: "text/plain",
				Version:     textETag1,
				Revision:    "r1",
				Size:        3,
				Modified:    modified,
			}},
			{Kind: types.ChangeUpsert, Ref: textDocsB, ACL: nil, Item: &types.Item{
				Ref: textDocsB, Name: textDocsB, ContentType: "", Version: textETag2,
				Revision: "", Size: 4, Modified: time.Time{},
			}},
		},
		NextCursor: "t2",
		HasMore:    true,
	}, page)

	last, err := source.Changes(ctx, page.NextCursor, changesListPageLimit)
	require.NoError(t, err)
	require.Empty(t, last.Changes)
	require.Empty(t, last.NextCursor)
	require.False(t, last.HasMore)
}

// TestChangesAdapter_Failures tests how AsContentSource reports what it cannot do.
//
// Why this test is important:
//   - A transient listing failure must stay retryable; an unreadable time must not
//     become a silent zero that hides a changed object; and the existing kinds expose
//     neither bodies nor ACLs, which must be a terminal refusal, not an empty answer.
//
// What it tests:
//   - A ListPage CodeUnavailable comes out with the same code; an unparsable
//     LastModified is CodeInternal naming the key; Fetch and Permissions are
//     CodeInvalidInput; TestConnection delegates.
func TestChangesAdapter_Failures(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	ctrl := gomock.NewController(t)
	listing := mocks.NewMockConnectorSource(ctrl)

	listing.EXPECT().ListPage(gomock.Any(), "", 0).
		Return(nil, "", apperr.New(apperr.CodeUnavailable, "slow down"))
	listing.EXPECT().ListPage(gomock.Any(), "bad", 0).Return(
		[]interfaces.StorageObject{fixtures.Build(func(o *interfaces.StorageObject) {
			o.Key = textDocsA
			o.LastModified = "yesterday"
		})}, "", nil,
	)
	listing.EXPECT().TestConnection(gomock.Any()).Return(changesReachable, nil)

	source := connector.AsContentSource(listing)

	_, err := source.Changes(ctx, "", 0)
	require.True(t, apperr.Is(err, apperr.CodeUnavailable), err)

	_, err = source.Changes(ctx, "bad", 0)
	require.True(t, apperr.Is(err, apperr.CodeInternal), err)
	require.ErrorContains(t, err, textDocsA)

	_, err = source.Fetch(ctx, textDocsA)
	require.True(t, apperr.Is(err, apperr.CodeInvalidInput), err)

	_, err = source.Permissions(ctx, textDocsA)
	require.True(t, apperr.Is(err, apperr.CodeInvalidInput), err)

	n, err := source.TestConnection(ctx)
	require.NoError(t, err)
	require.Equal(t, changesReachable, n)
}
