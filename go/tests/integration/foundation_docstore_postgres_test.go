//go:build integration

package integration_test

import (
	"context"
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

	nodes, refs, _ := newCASStores(t)

	kind, err := docstore.NewProtoKind(docstoreKind, 1,
		new(descriptorpb.FileDescriptorProto),
		docstore.SplitField{Path: "message_type", Key: "name"})
	require.NoError(t, err)

	registry := docstore.NewRegistry()
	require.NoError(t, registry.Register(&kind))

	when, err := time.Parse(time.RFC3339, docstoreEpoch)
	require.NoError(t, err)

	return docstore.New(nodes, refs, registry), when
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
