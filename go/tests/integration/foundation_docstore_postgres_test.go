//go:build integration

package integration_test

import (
	"context"
	"database/sql"
	"strconv"
	"sync"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/descriptorpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/docstore"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stores/sqltx"
)

const (
	// docstoreSavers is how many editors save from the same version at once.
	docstoreSavers = 8
	// docstoreScope is the document the editors share.
	docstoreScope = "doc-race"
	// docstoreKind is the kind the document is saved as.
	docstoreKind = "descriptor"
	// docstoreEpoch is the time of the seed commit.
	docstoreEpoch = "2026-10-01T09:00:00Z"
	// docstoreHistory is how many commits the winner's history holds: it and the seed.
	docstoreHistory = 2
	// docstorePinClass is the rollback ref class of the kind; docstorePin is in it.
	docstorePinClass = "pin/*"
	docstorePin      = "pin/x"
	// docstoreEdit is the message of an edit and the origin fact of a save.
	docstoreEdit = "edit"
	// docstoreTxBudget bounds the transaction test: a deadlock fails it instead of
	// hanging the suite.
	docstoreTxBudget = 30 * time.Second
)

// docstoreFile builds a descriptor document with one message named after the editor.
func docstoreFile(editor string) *descriptorpb.FileDescriptorProto {
	shared := new(descriptorpb.DescriptorProto)

	shared.Name = new("Widget")

	own := new(descriptorpb.DescriptorProto)

	own.Name = new(editor)

	file := new(descriptorpb.FileDescriptorProto)

	file.Name = new("widgets.proto")
	file.Package = new("shop")
	file.MessageType = []*descriptorpb.DescriptorProto{shared, own}

	return file
}

// docstoreResult is one editor's outcome.
type docstoreResult struct {
	// err is the save's error, nil for the winner.
	err error
	// hash is the commit the save returned.
	hash types.Hash
}

// newDocstore builds a store over a real Postgres, with the descriptor kind
// registered, and returns it with the seed commit's time.
func newDocstore(t *testing.T) (*docstore.Store, time.Time) {
	t.Helper()

	store, when, _ := newCheckedDocstore(t, nil)

	return store, when
}

// newCheckedDocstore builds a store over a real Postgres whose descriptor kind declares
// the docstorePinClass rollback refs and runs validate on every save, and returns it
// with the seed commit's time and the database it runs on.
func newCheckedDocstore(
	t *testing.T,
	validate func(context.Context, *docstore.SaveCheck) error,
) (*docstore.Store, time.Time, *sql.DB) {
	t.Helper()

	nodes, refs, pool := newCASStores(t)

	kind, err := docstore.NewProtoKind(docstoreKind, 1,
		new(descriptorpb.FileDescriptorProto),
		docstore.SplitField{Path: "message_type", Key: "name"})
	require.NoError(t, err)

	kind.RollbackRefs = []string{docstorePinClass}
	kind.ValidateSave = validate

	registry := docstore.NewRegistry()
	require.NoError(t, registry.Register(&kind))

	when, err := time.Parse(time.RFC3339, docstoreEpoch)
	require.NoError(t, err)

	return docstore.New(nodes, refs, registry), when, pool
}

// saveChain saves one version per editor on the draft, each on top of the last, and
// returns their commits, oldest first.
func saveChain(
	t *testing.T,
	store *docstore.Store,
	when time.Time,
	editors ...string,
) []types.Hash {
	t.Helper()

	var parent types.Hash

	chain := make([]types.Hash, 0, len(editors))

	for idx, editor := range editors {
		head, err := store.Save(context.Background(), &docstore.SaveRequest{
			Scope: docstoreScope, Kind: docstoreKind, Doc: docstoreFile(editor),
			Parent: parent, Author: editor, Message: docstoreEdit, Meta: nil, Facts: nil,
			At: when.Add(time.Duration(idx) * time.Hour),
		})
		require.NoError(t, err)

		chain = append(chain, head)
		parent = head
	}

	return chain
}

// raceSaves releases docstoreSavers saves from parent at once and returns each
// outcome.
func raceSaves(
	t *testing.T,
	store *docstore.Store,
	parent types.Hash,
	when time.Time,
) []docstoreResult {
	t.Helper()

	results := make([]docstoreResult, docstoreSavers)
	start := make(chan struct{})

	var group sync.WaitGroup

	for idx := range docstoreSavers {
		group.Go(func() {
			<-start

			editor := "editor-" + strconv.Itoa(idx)

			results[idx].hash, results[idx].err = store.Save(
				context.Background(), &docstore.SaveRequest{
					Scope: docstoreScope, Kind: docstoreKind, Doc: docstoreFile(editor),
					Parent: parent, Author: editor, Message: "race", At: when, Meta: nil,
					Facts: nil,
				})
		})
	}

	close(start)
	group.Wait()

	return results
}

// TestDocstorePostgres_ConcurrentSaves tests concurrent saves on a real database.
//
// Why this test is important:
//   - Two editors saving from one version is the race a versioned document store exists
//     to settle: the winner must be exactly one, and every loser must learn the winner's
//     head from the error. Only real Postgres shows that the ref's compare-and-swap and
//     the insert-only nodes hold under true concurrency; no mock can.
//
// What it tests:
//   - docstoreSavers goroutines save different documents on top of one parent,
//     released together: exactly one succeeds.
//   - Every loser gets CodeConflict whose details carry the winner's commit as the head.
//   - The draft ref names the winner; Get returns the winner's document, and History
//     lists the winner on top of the seed.
func TestDocstorePostgres_ConcurrentSaves(t *testing.T) {
	t.Parallel()

	store, when := newDocstore(t)
	ctx := context.Background()

	parent, err := store.Save(ctx, &docstore.SaveRequest{
		Scope: docstoreScope, Kind: docstoreKind, Doc: docstoreFile("seed"),
		Parent: types.Hash{}, Author: "seed", Message: "first", At: when, Meta: nil,
		Facts: nil,
	})
	require.NoError(t, err)

	results := raceSaves(t, store, parent, when.Add(time.Hour))

	var winners []types.Hash

	for _, result := range results {
		if result.err == nil {
			winners = append(winners, result.hash)
		}
	}

	require.Len(t, winners, 1, "exactly one save wins")

	for idx, result := range results {
		if result.err == nil {
			continue
		}

		var appErr *apperr.AppError

		require.ErrorAs(t, result.err, &appErr)
		assert.Equal(t, apperr.CodeConflict, appErr.Code, "loser %d", idx)
		assert.Equal(t, winners[0].String(), appErr.Details[docstore.DetailHead],
			"loser %d", idx)
	}

	assertWinner(t, store, parent, winners[0])
}

// assertWinner checks that the draft names the winner and that its document and history
// read back.
func assertWinner(t *testing.T, store *docstore.Store, parent, winner types.Hash) {
	t.Helper()

	ctx := context.Background()

	head, err := store.Head(ctx, docstoreScope, docstore.RefDraft)
	require.NoError(t, err)
	assert.Equal(t, winner, head)

	doc, commit, err := store.Get(ctx, docstoreScope, docstoreKind, winner)
	require.NoError(t, err)
	assert.True(t, proto.Equal(docstoreFile(commit.Author), doc))

	history, _, err := store.History(ctx, docstoreScope, winner, docstore.Page{
		After: types.Hash{}, Limit: 0,
	})
	require.NoError(t, err)
	require.Len(t, history, docstoreHistory)
	assert.Equal(t, []types.Hash{parent}, history[0].Parents)
	assert.Equal(t, "seed", history[1].Author)
}

// TestDocstorePostgres_RollbackRefRace tests concurrent rollbacks on a real database.
//
// Why this test is important:
//   - Rolling an environment back is an operator action two people can take at once;
//     only real Postgres shows that the ref's compare-and-swap lets exactly one move win
//     when every move starts from the same value and goes backward.
//
// What it tests:
//   - docstoreSavers goroutines move docstorePin from the head of a three-commit history
//     back to the second commit, released together: exactly one succeeds and every
//     other is CodeConflict.
//   - A later move from the second commit back to the first succeeds and the ref names
//     it; moving it again onto the value it holds is nil (the ref store refuses a move
//     that changes nothing, so the store must not issue one).
func TestDocstorePostgres_RollbackRefRace(t *testing.T) {
	t.Parallel()

	store, when := newDocstore(t)
	ctx := context.Background()
	chain := saveChain(t, store, when, "first", "second", "third")
	head := chain[len(chain)-1]

	require.NoError(t, store.MoveRollbackRef(ctx, docstoreScope, docstoreKind,
		docstorePin, types.Hash{}, head))

	errs := make([]error, docstoreSavers)
	start := make(chan struct{})

	var group sync.WaitGroup

	for idx := range docstoreSavers {
		group.Go(func() {
			<-start

			errs[idx] = store.MoveRollbackRef(context.Background(), docstoreScope,
				docstoreKind, docstorePin, head, chain[1])
		})
	}

	close(start)
	group.Wait()

	won := 0

	for idx, err := range errs {
		if err == nil {
			won++

			continue
		}

		assert.True(t, apperr.Is(err, apperr.CodeConflict), "mover %d: %v", idx, err)
	}

	require.Equal(t, 1, won, "exactly one rollback wins")

	current, err := store.Head(ctx, docstoreScope, docstorePin)
	require.NoError(t, err)
	require.Equal(t, chain[1], current)
	require.NoError(t, store.MoveRollbackRef(ctx, docstoreScope, docstoreKind,
		docstorePin, current, chain[0]))
	require.NoError(t, store.MoveRollbackRef(ctx, docstoreScope, docstoreKind,
		docstorePin, chain[0], chain[0]))

	current, err = store.Head(ctx, docstoreScope, docstorePin)
	require.NoError(t, err)
	assert.Equal(t, chain[0], current)
}

// TestDocstorePostgres_ValidatedSaveInsideATransaction tests ValidateSave's read in a
// transaction on one connection.
//
// Why this test is important:
//   - A consumer saves inside its own transaction to keep the document and its other
//     rows consistent; the published read ValidateSave needs must run on that
//     transaction, one statement at a time, or a pool of one connection deadlocks.
//
// What it tests:
//   - With the pool capped at one connection, a save run through sqltx.WithTransaction
//     completes within docstoreTxBudget, its validator sees the published document,
//     its commit and the facts, and the draft names the new commit after the commit.
func TestDocstorePostgres_ValidatedSaveInsideATransaction(t *testing.T) {
	t.Parallel()

	var seen docstore.SaveCheck

	store, when, pool := newCheckedDocstore(t,
		func(_ context.Context, check *docstore.SaveCheck) error {
			seen = *check

			return nil
		})
	ctx, cancel := context.WithTimeout(context.Background(), docstoreTxBudget)
	t.Cleanup(cancel)

	released := saveChain(t, store, when, "released")[0]
	require.NoError(t, store.Publish(ctx, docstoreScope, docstoreKind,
		docstore.RefPublished, released))

	pool.SetMaxOpenConns(1)

	var saved types.Hash

	err := sqltx.New(pool).WithTransaction(ctx, func(ctx context.Context) error {
		var saveErr error

		saved, saveErr = store.Save(ctx, &docstore.SaveRequest{
			Scope: docstoreScope, Kind: docstoreKind, Doc: docstoreFile("edited"),
			Parent: released, Author: "edited", Message: docstoreEdit, Meta: nil,
			At: when.Add(time.Hour), Facts: map[string]string{"origin": docstoreEdit},
		})

		return saveErr
	})
	require.NoError(t, err)

	assert.True(t, proto.Equal(docstoreFile("released"), seen.Published))
	assert.Equal(t, released, seen.PublishedCommit)
	assert.Equal(t, docstoreEdit, seen.Facts["origin"])

	head, err := store.Head(ctx, docstoreScope, docstore.RefDraft)
	require.NoError(t, err)
	assert.Equal(t, saved, head)
}
