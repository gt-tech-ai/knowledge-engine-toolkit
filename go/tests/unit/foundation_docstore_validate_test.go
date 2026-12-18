package unit_test

import (
	"context"
	"sync"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"
	"google.golang.org/protobuf/proto"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/docstore"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

const (
	// dsFactKey and dsFactValue are the fact a save carries: where it came from.
	dsFactKey   = "origin"
	dsFactValue = "import"
	// dsRuleKey is the error detail a refusing validator sets.
	dsRuleKey = "rule"
	// dsReadPause holds each node read open long enough for an overlap to show.
	dsReadPause = time.Millisecond
)

// dsValidating returns a store over mocks whose kind runs validate on every save.
func dsValidating(
	t *testing.T,
	validate func(context.Context, *docstore.SaveCheck) error,
) (*docstore.Store, *mocks.MockNodeStore, *mocks.MockRefStore) {
	t.Helper()

	kind := dsProtoKind(t)

	kind.ValidateSave = validate

	nodes, refs := dsMocks(t)

	return docstore.New(nodes, refs, dsRegistry(t, kind)), nodes, refs
}

// dsAcceptWrites lets a save store its nodes and move the draft.
func dsAcceptWrites(nodes *mocks.MockNodeStore, refs *mocks.MockRefStore) {
	nodes.EXPECT().Put(gomock.Any(), gomock.Any()).
		Return(types.PutResult{Stored: true, Conflict: false}, nil).AnyTimes()
	refs.EXPECT().Move(gomock.Any(), gomock.Any()).Return(true, nil)
}

// dsExpectPublished makes the published ref of dsScope name head, or not exist when
// head is zero, once.
func dsExpectPublished(refs *mocks.MockRefStore, head types.Hash) {
	key := types.RefKey{Scope: dsScope, Name: docstore.RefPublished}
	if head.IsZero() {
		refs.EXPECT().Ref(gomock.Any(), key).
			Return(types.Hash{}, apperr.New(apperr.CodeNotFound, "none"))

		return
	}

	refs.EXPECT().Ref(gomock.Any(), key).Return(head, nil)
}

// dsSaveWithFacts saves doc over parent with the fixture facts.
func dsSaveWithFacts(
	store *docstore.Store,
	doc proto.Message,
	parent types.Hash,
) (types.Hash, error) {
	return store.Save(context.Background(), &docstore.SaveRequest{
		Scope: dsScope, Kind: dsKindName, Doc: doc, Parent: parent,
		Author: "ada", Message: "edit", At: time.Time{}, Meta: nil,
		Facts: map[string]string{dsFactKey: dsFactValue},
	})
}

// TestDocstore_ValidateSaveSeesThePublishedDocumentAndFacts tests ValidateSave's input.
//
// Why this test is important:
//   - A rule such as "a published document may only change by an import" needs both
//     the released version and the save's facts; a validator handed less would let a
//     consumer enforce it in a service a new writer could skip.
//
// What it tests:
//   - The check carries the saved document, the decoded published document, the
//     published commit, the request's facts and the scope, and the save goes on.
func TestDocstore_ValidateSaveSeesThePublishedDocumentAndFacts(t *testing.T) {
	t.Parallel()

	var seen docstore.SaveCheck

	store, nodes, refs := dsValidating(t,
		func(_ context.Context, check *docstore.SaveCheck) error {
			seen = *check

			return nil
		})
	released := dsFile(dsMessage(dsWidget, textID))
	hashes, bodies := dsChain(t, dsProtoKind(t), released)
	edited := dsFile(dsMessage(dsWidget, textID, textLabel))

	dsServe(nodes, bodies)
	dsExpectPublished(refs, hashes[0])
	dsAcceptWrites(nodes, refs)

	_, err := dsSaveWithFacts(store, edited, hashes[0])
	require.NoError(t, err)

	assert.True(t, proto.Equal(edited, seen.Doc))
	assert.True(t, proto.Equal(released, seen.Published))
	assert.Equal(t, hashes[0], seen.PublishedCommit)
	assert.Equal(t, map[string]string{dsFactKey: dsFactValue}, seen.Facts)
	assert.Equal(t, dsScope, seen.Scope)
}

// TestDocstore_ValidateSaveWithNothingPublishedSeesNil tests a scope never published.
//
// Why this test is important:
//   - The first saves of a document happen before any release; the validator must be
//     told plainly that nothing is published rather than fail the save on a missing
//     ref.
//
// What it tests:
//   - With no published ref, the check's Published is nil and PublishedCommit zero, and
//     the save goes on.
func TestDocstore_ValidateSaveWithNothingPublishedSeesNil(t *testing.T) {
	t.Parallel()

	var seen docstore.SaveCheck

	store, nodes, refs := dsValidating(t,
		func(_ context.Context, check *docstore.SaveCheck) error {
			seen = *check

			return nil
		})

	dsExpectPublished(refs, types.Hash{})
	dsAcceptWrites(nodes, refs)

	_, err := dsSaveWithFacts(store, dsFile(dsMessage(dsWidget)), types.Hash{})
	require.NoError(t, err)

	assert.Nil(t, seen.Published)
	assert.True(t, seen.PublishedCommit.IsZero())
	assert.Equal(t, dsFactValue, seen.Facts[dsFactKey])
}

// TestDocstore_ValidateSaveRefusalWritesNothing tests a refused save.
//
// Why this test is important:
//   - A refusal must leave the store as it was and reach the caller as the validator
//     wrote it: a re-coded or detail-less error would turn a precise rule into a
//     generic failure the consumer cannot map back.
//
// What it tests:
//   - The validator's coded error is returned as it is (the same error, its code and
//     its details), and no node is put and no ref moved (the mocks expect neither).
func TestDocstore_ValidateSaveRefusalWritesNothing(t *testing.T) {
	t.Parallel()

	refusal := apperr.WithDetails(
		apperr.New(apperr.CodeFailedPrecondition, "released documents are frozen"),
		map[string]string{dsRuleKey: "frozen"},
	)
	store, _, refs := dsValidating(t,
		func(context.Context, *docstore.SaveCheck) error { return refusal })

	dsExpectPublished(refs, types.Hash{})

	head, err := dsSaveWithFacts(store, dsFile(dsMessage(dsWidget)), types.Hash{})
	assert.True(t, head.IsZero())
	require.ErrorIs(t, err, refusal)
	assert.True(t, apperr.Is(err, apperr.CodeFailedPrecondition))

	var appErr *apperr.AppError

	require.ErrorAs(t, err, &appErr)
	assert.Equal(t, "frozen", appErr.Details[dsRuleKey])
}

// TestDocstore_ValidateSaveReadsOneNodeAtATime tests the published read's concurrency.
//
// Why this test is important:
//   - A consumer may save inside a transaction on a single connection; a published read
//     that fanned out would issue concurrent statements on that connection and could
//     deadlock, so the read inside Save must be strictly sequential.
//
// What it tests:
//   - Over a published document of three split elements, the node store never has more
//     than one Get in flight, and every node of the document is read.
func TestDocstore_ValidateSaveReadsOneNodeAtATime(t *testing.T) {
	t.Parallel()

	store, nodes, refs := dsValidating(t,
		func(context.Context, *docstore.SaveCheck) error { return nil })
	hashes, bodies := dsChain(t, dsProtoKind(t),
		dsFile(dsMessage(dsWidget), dsMessage(dsGadget), dsMessage(dsGizmo)))

	var (
		lock                  sync.Mutex
		inFlight, peak, reads int
	)

	enter := func(delta int) {
		lock.Lock()
		defer lock.Unlock()

		inFlight += delta

		peak = max(peak, inFlight)

		reads += max(delta, 0)
	}

	nodes.EXPECT().Get(gomock.Any(), gomock.Any()).DoAndReturn(
		func(_ context.Context, key types.NodeKey) (types.Node, error) {
			enter(1)
			time.Sleep(dsReadPause)
			enter(-1)

			return types.Node{Body: bodies[key.Hash], Key: key}, nil
		},
	).AnyTimes()
	dsExpectPublished(refs, hashes[0])
	dsAcceptWrites(nodes, refs)

	_, err := dsSaveWithFacts(store, dsFile(dsMessage(dsWidget)), hashes[0])
	require.NoError(t, err)

	assert.Equal(t, 1, peak, "the published read never overlaps")
	assert.Len(t, bodies, reads, "the commit and every node are read once")
}

// TestDocstore_SaveWithoutValidateSaveReadsNothingPublished tests the default path.
//
// Why this test is important:
//   - Only a kind that sets ValidateSave pays for the published read; every other save
//     must cost exactly what it did before the hook existed.
//
// What it tests:
//   - A save of a kind with no ValidateSave reads no ref and no node (the mocks expect
//     only the writes).
func TestDocstore_SaveWithoutValidateSaveReadsNothingPublished(t *testing.T) {
	t.Parallel()

	nodes, refs := dsMocks(t)
	store := docstore.New(nodes, refs, dsRegistry(t, dsProtoKind(t)))

	dsAcceptWrites(nodes, refs)

	_, err := dsSaveWithFacts(store, dsFile(dsMessage(dsWidget)), types.Hash{})
	require.NoError(t, err)
}
