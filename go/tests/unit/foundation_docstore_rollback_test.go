package unit_test

import (
	"context"
	"maps"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/docstore"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

const (
	// dsPinClass is the rollback ref class the fixture kinds declare.
	dsPinClass = "pin/*"
	// dsPinStaging and dsPinNested are refs in the class; the second has a slash in
	// its remainder.
	dsPinStaging = "pin/staging"
	dsPinNested  = "pin/eu/prod"
	// dsOtherScope is a second document's scope, which holds none of the fixture's
	// commits.
	dsOtherScope = "doc-2"
)

// dsRollbackStore returns a store over mocks whose kind declares the staging ref as a
// forward-only ref and dsPinClass as its rollback class, serving bodies.
func dsRollbackStore(
	t *testing.T,
	bodies map[types.Hash][]byte,
) (*docstore.Store, *mocks.MockRefStore) {
	t.Helper()

	kind := dsProtoKind(t)

	kind.Refs = []string{textStaging}
	kind.RollbackRefs = []string{dsPinClass}

	nodes, refs := dsMocks(t)

	dsServe(nodes, bodies)

	return docstore.New(nodes, refs, dsRegistry(t, kind)), refs
}

// dsThreeCommits returns a three-commit chain, oldest first, with its bodies.
func dsThreeCommits(
	t *testing.T,
) (hashes []types.Hash, bodies map[types.Hash][]byte) {
	t.Helper()

	return dsChain(t, dsProtoKind(t),
		dsFile(dsMessage(dsWidget)),
		dsFile(dsMessage(dsGadget)),
		dsFile(dsMessage(dsGizmo)),
	)
}

// dsExpectDraft makes the draft ref of dsScope name head, once.
func dsExpectDraft(refs *mocks.MockRefStore, head types.Hash) {
	refs.EXPECT().
		Ref(gomock.Any(), types.RefKey{Scope: dsScope, Name: docstore.RefDraft}).
		Return(head, nil)
}

// TestDocstore_RegistryRefusesBadRollbackRefs tests Register's rollback ref checks.
//
// Why this test is important:
//   - A rollback ref may move backward, so a pattern that covered the draft, the
//     published ref or a forward-only ref would let MoveRollbackRef rewind the very refs
//     whose forward-only rule readers trust; the registry must refuse it at boot.
//
// What it tests:
//   - A kind declaring dsPinClass registers.
//   - A pattern without the trailing star, with an empty prefix, with a second star, or
//     matching the draft, the published ref or one of the kind's Refs is
//     CodeInvalidInput.
func TestDocstore_RegistryRefusesBadRollbackRefs(t *testing.T) {
	t.Parallel()

	good := dsProtoKind(t)

	good.Refs = []string{textStaging}
	good.RollbackRefs = []string{dsPinClass}

	require.NoError(t, docstore.NewRegistry().Register(good))

	for _, pattern := range []string{
		"pin", "", "*", "p*n/*", "dra*", "pub*", "stag*",
	} {
		bad := *good

		bad.RollbackRefs = []string{dsPinClass, pattern}

		err := docstore.NewRegistry().Register(&bad)
		assert.True(
			t,
			apperr.Is(err, apperr.CodeInvalidInput),
			dsFailFormat,
			pattern,
			err,
		)
	}
}

// TestDocstore_RollbackRefPatternMatches tests which names a rollback class covers.
//
// Why this test is important:
//   - A consumer names its rollback refs freely (one per environment, nested names
//     included); a pattern that stopped at a slash would refuse them, and one that
//     matched its bare prefix or a lookalike would let an unrelated ref rewind.
//
// What it tests:
//   - pin/staging and pin/eu/prod pass the class check and reach the commit read (an
//     unknown commit, so CodeNotFound).
//   - pin/ and pins/x are CodeInvalidInput before any read.
func TestDocstore_RollbackRefPatternMatches(t *testing.T) {
	t.Parallel()

	store, _ := dsRollbackStore(t, nil)
	ctx := context.Background()
	unknown := types.Hash{dsUnknownSeed}

	for _, ref := range []string{dsPinStaging, dsPinNested} {
		err := store.MoveRollbackRef(ctx, dsScope, dsKindName, ref, types.Hash{}, unknown)
		assert.True(t, apperr.Is(err, apperr.CodeNotFound), dsFailFormat, ref, err)
	}

	for _, ref := range []string{"pin/", "pins/x"} {
		err := store.MoveRollbackRef(ctx, dsScope, dsKindName, ref, types.Hash{}, unknown)
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), dsFailFormat, ref, err)
	}
}

// TestDocstore_MoveRollbackRefMovesBackward tests a rollback to an older commit.
//
// Why this test is important:
//   - Rolling an environment back to a known-good version is the reason rollback refs
//     exist: the ref must move to an ancestor by compare-and-swap from the value the
//     caller read, which no forward-only ref allows.
//
// What it tests:
//   - With the draft at C of A←B←C, the ref moves from C to A with exactly that move.
//   - The draft head itself is in its history: the ref moves from A to C.
func TestDocstore_MoveRollbackRefMovesBackward(t *testing.T) {
	t.Parallel()

	hashes, bodies := dsThreeCommits(t)
	store, refs := dsRollbackStore(t, bodies)
	ctx := context.Background()
	pin := types.RefKey{Scope: dsScope, Name: dsPinStaging}

	dsExpectDraft(refs, hashes[2])
	refs.EXPECT().
		Move(gomock.Any(), &types.RefMove{Key: pin, From: hashes[2], To: hashes[0]}).
		Return(true, nil)

	require.NoError(t, store.MoveRollbackRef(ctx, dsScope, dsKindName, dsPinStaging,
		hashes[2], hashes[0]))

	dsExpectDraft(refs, hashes[2])
	refs.EXPECT().
		Move(gomock.Any(), &types.RefMove{Key: pin, From: hashes[0], To: hashes[2]}).
		Return(true, nil)

	require.NoError(t, store.MoveRollbackRef(ctx, dsScope, dsKindName, dsPinStaging,
		hashes[0], hashes[2]))
}

// TestDocstore_MoveRollbackRefCreatesFromZero tests the first move of a rollback ref.
//
// Why this test is important:
//   - A rollback ref does not exist until a consumer first pins a version; creating it
//     must be the same compare-and-swap from the zero hash, so two first pins race
//     safely.
//
// What it tests:
//   - A move from the zero hash to a commit in the history creates the ref.
//   - A scope with no draft is CodeNotFound and moves nothing.
func TestDocstore_MoveRollbackRefCreatesFromZero(t *testing.T) {
	t.Parallel()

	hashes, bodies := dsThreeCommits(t)
	store, refs := dsRollbackStore(t, bodies)
	ctx := context.Background()

	dsExpectDraft(refs, hashes[2])
	refs.EXPECT().Move(gomock.Any(), &types.RefMove{
		Key: types.RefKey{
			Scope: dsScope,
			Name:  dsPinNested,
		},
		From: types.Hash{},
		To:   hashes[1],
	}).Return(true, nil)

	require.NoError(t, store.MoveRollbackRef(ctx, dsScope, dsKindName, dsPinNested,
		types.Hash{}, hashes[1]))

	refs.EXPECT().
		Ref(gomock.Any(), types.RefKey{Scope: dsScope, Name: docstore.RefDraft}).
		Return(types.Hash{}, apperr.New(apperr.CodeNotFound, "no draft"))

	err := store.MoveRollbackRef(ctx, dsScope, dsKindName, dsPinNested,
		types.Hash{}, hashes[1])
	assert.True(t, apperr.Is(err, apperr.CodeNotFound), "no draft: %v", err)
}

// TestDocstore_MoveRollbackRefRefusesKindAndUndeclaredRefs tests the ref class check.
//
// Why this test is important:
//   - MoveRollbackRef is the one call that moves a ref backward; reaching the draft,
//     the published ref or a forward-only ref through it would undo the guarantees
//     Save and Publish give.
//
// What it tests:
//   - draft, published, a declared forward-only ref and an undeclared name are each
//     CodeInvalidInput, with no ref read or move (the mock expects none).
func TestDocstore_MoveRollbackRefRefusesKindAndUndeclaredRefs(t *testing.T) {
	t.Parallel()

	hashes, bodies := dsThreeCommits(t)
	store, _ := dsRollbackStore(t, bodies)

	for _, ref := range []string{
		docstore.RefDraft, docstore.RefPublished, textStaging, "other/pin",
	} {
		err := store.MoveRollbackRef(context.Background(), dsScope, dsKindName, ref,
			hashes[2], hashes[0])
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), dsFailFormat, ref, err)
	}
}

// TestDocstore_MoveRollbackRefRefusesACommitOutsideTheHistory tests the history check.
//
// Why this test is important:
//   - A rollback restores a version the document had; pointing the ref at a commit of
//     a parallel chain in the same scope would serve content that was never this
//     document's draft.
//
// What it tests:
//   - A commit saved under the scope on a parallel chain is CodeFailedPrecondition, and
//     no ref moves.
func TestDocstore_MoveRollbackRefRefusesACommitOutsideTheHistory(t *testing.T) {
	t.Parallel()

	hashes, bodies := dsThreeCommits(t)
	sibling, siblingBodies := dsChain(t, dsProtoKind(t),
		dsFile(dsMessage(dsAdded)),
		dsFile(dsMessage(dsGone)),
	)

	maps.Copy(bodies, siblingBodies)

	store, refs := dsRollbackStore(t, bodies)

	dsExpectDraft(refs, hashes[2])

	err := store.MoveRollbackRef(context.Background(), dsScope, dsKindName, dsPinStaging,
		hashes[2], sibling[1])
	assert.True(t, apperr.Is(err, apperr.CodeFailedPrecondition), "parallel: %v", err)
}

// TestDocstore_MoveRollbackRefRefusesACommitOfAnotherScope tests the scope keying.
//
// Why this test is important:
//   - Commits are stored per scope; a rollback that resolved its target outside the
//     ref's own scope would point one document's ref at another document's version.
//
// What it tests:
//   - A target saved under dsScope, moved to under dsOtherScope, is CodeNotFound, with
//     no ref read or move (the mock expects none).
func TestDocstore_MoveRollbackRefRefusesACommitOfAnotherScope(t *testing.T) {
	t.Parallel()

	hashes, bodies := dsThreeCommits(t)
	store, _ := dsRollbackStore(t, bodies)

	err := store.MoveRollbackRef(context.Background(), dsOtherScope, dsKindName,
		dsPinStaging, hashes[2], hashes[0])
	assert.True(t, apperr.Is(err, apperr.CodeNotFound), "other scope: %v", err)
}

// TestDocstore_MoveRollbackRefOntoItsOwnValueWritesNothing tests the no-op move.
//
// Why this test is important:
//   - A caller retries a rollback after a timeout, or pins the commit the ref already
//     names; the ref store refuses a move that changes nothing, so the store must
//     answer from the ref itself instead of failing a move that already holds.
//
// What it tests:
//   - When the ref names the target, the move is nil with no Move call.
//   - When the ref names another commit, it is CodeConflict carrying that commit under
//     DetailHead, with no Move call.
func TestDocstore_MoveRollbackRefOntoItsOwnValueWritesNothing(t *testing.T) {
	t.Parallel()

	hashes, bodies := dsThreeCommits(t)
	pin := types.RefKey{Scope: dsScope, Name: dsPinStaging}

	store, refs := dsRollbackStore(t, bodies)
	refs.EXPECT().Ref(gomock.Any(), pin).Return(hashes[0], nil)

	require.NoError(t, store.MoveRollbackRef(context.Background(), dsScope, dsKindName,
		dsPinStaging, hashes[0], hashes[0]))

	moved, movedRefs := dsRollbackStore(t, bodies)
	movedRefs.EXPECT().Ref(gomock.Any(), pin).Return(hashes[1], nil)

	err := moved.MoveRollbackRef(context.Background(), dsScope, dsKindName,
		dsPinStaging, hashes[0], hashes[0])
	require.True(t, apperr.Is(err, apperr.CodeConflict), "ref elsewhere: %v", err)

	var appErr *apperr.AppError

	require.ErrorAs(t, err, &appErr)
	assert.Equal(t, hashes[1].String(), appErr.Details[docstore.DetailHead])
}

// TestDocstore_MoveRollbackRefLostRaceReturnsHead tests a lost rollback race.
//
// Why this test is important:
//   - Two operators rolling the same ref back at once must produce one winner and one
//     conflict that names the ref's head, so the loser can re-read and decide again.
//
// What it tests:
//   - When the ref store refuses the move, MoveRollbackRef is CodeConflict whose
//     details carry the ref's current head under DetailHead.
func TestDocstore_MoveRollbackRefLostRaceReturnsHead(t *testing.T) {
	t.Parallel()

	hashes, bodies := dsThreeCommits(t)
	store, refs := dsRollbackStore(t, bodies)
	pin := types.RefKey{Scope: dsScope, Name: dsPinStaging}

	dsExpectDraft(refs, hashes[2])
	refs.EXPECT().Move(gomock.Any(), gomock.Any()).Return(false, nil)
	refs.EXPECT().Ref(gomock.Any(), pin).Return(hashes[1], nil)

	err := store.MoveRollbackRef(context.Background(), dsScope, dsKindName, dsPinStaging,
		hashes[2], hashes[0])
	require.True(t, apperr.Is(err, apperr.CodeConflict), "%v", err)

	var appErr *apperr.AppError

	require.ErrorAs(t, err, &appErr)
	assert.Equal(t, hashes[1].String(), appErr.Details[docstore.DetailHead])
}

// TestDocstore_PublishRefusesARollbackRef tests that Publish keeps to forward-only refs.
//
// Why this test is important:
//   - Forward-only refs and rollback refs must never mix: if Publish accepted a rollback
//     ref, the same name could be moved both ways and neither rule would hold.
//
// What it tests:
//   - Publish to a ref in the kind's rollback class is CodeInvalidInput, with no ref
//     read or move.
func TestDocstore_PublishRefusesARollbackRef(t *testing.T) {
	t.Parallel()

	hashes, bodies := dsThreeCommits(t)
	store, _ := dsRollbackStore(t, bodies)

	err := store.Publish(
		context.Background(),
		dsScope,
		dsKindName,
		dsPinStaging,
		hashes[2],
	)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "%v", err)
}
