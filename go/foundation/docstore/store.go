package docstore

import (
	"context"
	"slices"
	"time"

	"golang.org/x/sync/errgroup"
	"google.golang.org/protobuf/proto"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// Store saves, reads and publishes versioned documents over a NodeStore and a RefStore
// (from stores/cas.NewFromConfig; the stub kind keeps nothing, so a store that has to
// read back needs a real kind). Retry, tracing and metrics decorate those two
// interfaces at the composition root.
type Store struct {
	// nodes holds the document nodes and the commits.
	nodes interfaces.NodeStore

	// refs holds the draft and published refs.
	refs interfaces.RefStore

	// registry resolves a kind name to its encoding.
	registry *Registry
}

// New returns a Store over the given stores, resolving kinds through registry.
func New(
	nodes interfaces.NodeStore,
	refs interfaces.RefStore,
	registry *Registry,
) *Store {
	return &Store{nodes: nodes, refs: refs, registry: registry}
}

// SaveRequest is one save of a document.
type SaveRequest struct {
	// At is the commit time; the caller supplies it (the package has no clock).
	At time.Time

	// Doc is the document, of the kind's message type.
	Doc proto.Message

	// Meta is free-form metadata stored on the commit.
	Meta map[string]string

	// Facts are caller-supplied facts a kind's ValidateSave reads (a lifecycle state,
	// a save's origin); they are never stored.
	Facts map[string]string

	// Scope owns the document: its nodes, commits and refs. It is opaque.
	Scope string

	// Kind names a registered kind.
	Kind string

	// Author is who saved the version.
	Author string

	// Message describes the version.
	Message string

	// Parent is the commit the editor started from, which the draft ref must still
	// name; the zero hash creates the document.
	Parent types.Hash
}

// Save stores the document's nodes and a commit over them, then moves the draft ref
// from req.Parent to the commit by compare-and-swap, and returns the commit's hash.
// Nodes are insert-only, so a lost race leaves harmless unreferenced nodes. When the
// draft no longer names req.Parent, Save returns CodeConflict whose details carry the
// current head under DetailHead; the caller rebases and saves again. An unknown kind is
// CodeNotFound; a document the kind refuses is CodeInvalidInput. When the kind sets
// ValidateSave, Save first reads the published document and hands it, with the
// request's Facts, to the validator, whose error is returned unchanged with nothing
// written. That read goes one node at a time, never concurrently, so Save stays safe
// inside a transaction on a single connection.
func (s *Store) Save(ctx context.Context, req *SaveRequest) (types.Hash, error) {
	kind, err := s.registry.Kind(req.Kind)
	if err != nil {
		return types.Hash{}, err
	}

	tree, err := s.checkedTree(ctx, &kind, req)
	if err != nil {
		return types.Hash{}, err
	}

	for hash, body := range tree.Bodies {
		err = s.put(ctx, req.Scope, hash, body)
		if err != nil {
			return types.Hash{}, err
		}
	}

	head, err := s.putCommit(ctx, req, tree.Root)
	if err != nil {
		return types.Hash{}, err
	}

	err = s.move(ctx, req.Scope, RefDraft, req.Parent, head)
	if err != nil {
		return types.Hash{}, err
	}

	return head, nil
}

// encodeDocument validates a document with its kind and encodes it.
func encodeDocument(kind *Kind, doc proto.Message) (Tree, error) {
	if kind.Validate != nil {
		err := kind.Validate(doc)
		if err != nil {
			return Tree{}, err
		}
	}

	return kind.Encode(doc)
}

// Head returns the commit a ref names, or CodeNotFound.
func (s *Store) Head(ctx context.Context, scope, ref string) (types.Hash, error) {
	return s.refs.Ref(ctx, types.RefKey{Scope: scope, Name: ref})
}

// Get returns the document and the commit at a commit hash. The commit is verified
// against its address and every node against its own.
func (s *Store) Get(
	ctx context.Context,
	scope, kind string,
	commit types.Hash,
) (proto.Message, Commit, error) {
	registered, err := s.registry.Kind(kind)
	if err != nil {
		return nil, Commit{}, err
	}

	saved, err := s.commit(ctx, scope, commit)
	if err != nil {
		return nil, Commit{}, err
	}

	doc, err := registered.Decode(ctx, saved.Root, s.getter(scope))
	if err != nil {
		return nil, Commit{}, err
	}

	return doc, saved, nil
}

// Publish moves a ref to a commit, forward only: the ref (RefPublished, or one the kind
// declares in Refs) must not exist yet or must name an ancestor of the commit.
// Publishing the commit a ref already names is a no-op. A commit that does not descend
// from the ref's is CodeFailedPrecondition and the ref is unchanged; an unknown commit
// is CodeNotFound; a ref the kind does not allow (the draft included) is
// CodeInvalidInput; a lost race is CodeConflict carrying the head. Checking descent
// reads the commits between the two, one Getter call per generation (its Gets run
// concurrently).
func (s *Store) Publish(
	ctx context.Context,
	scope, kind, ref string,
	commit types.Hash,
) error {
	registered, err := s.registry.Kind(kind)
	if err != nil {
		return err
	}

	if ref != RefPublished && !slices.Contains(registered.Refs, ref) {
		return apperr.New(apperr.CodeInvalidInput,
			"docstore: kind "+kind+" does not publish to ref "+ref)
	}

	_, err = s.commit(ctx, scope, commit)
	if err != nil {
		return err
	}

	return s.forward(ctx, scope, ref, commit)
}

// checkedTree validates a save with its kind (Validate, then ValidateSave) and encodes
// its document; nothing is written.
func (s *Store) checkedTree(
	ctx context.Context,
	kind *Kind,
	req *SaveRequest,
) (Tree, error) {
	tree, err := encodeDocument(kind, req.Doc)
	if err != nil {
		return Tree{}, err
	}

	err = s.validateSave(ctx, kind, req)
	if err != nil {
		return Tree{}, err
	}

	return tree, nil
}

// forward moves a ref to commit when it is unset or names an ancestor.
func (s *Store) forward(ctx context.Context, scope, ref string, commit types.Hash) error {
	current, err := s.Head(ctx, scope, ref)
	if apperr.Is(err, apperr.CodeNotFound) {
		return s.move(ctx, scope, ref, types.Hash{}, commit)
	}

	if err != nil || current == commit {
		return err
	}

	err = s.requireDescendant(ctx, scope, commit, current)
	if err != nil {
		return err
	}

	return s.move(ctx, scope, ref, current, commit)
}

// putCommit stores the commit of a save over the document at root.
func (s *Store) putCommit(
	ctx context.Context,
	req *SaveRequest,
	root types.Hash,
) (types.Hash, error) {
	commit := Commit{
		At: req.At, Meta: req.Meta, Author: req.Author, Message: req.Message,
		Parents: nil, Root: root,
	}
	if !req.Parent.IsZero() {
		commit.Parents = []types.Hash{req.Parent}
	}

	hash, body, err := EncodeCommit(&commit)
	if err != nil {
		return types.Hash{}, err
	}

	err = s.put(ctx, req.Scope, hash, body)
	if err != nil {
		return types.Hash{}, err
	}

	return hash, nil
}

// requireDescendant refuses a commit that does not descend from ancestor with
// CodeFailedPrecondition.
func (s *Store) requireDescendant(
	ctx context.Context,
	scope string,
	commit, ancestor types.Hash,
) error {
	descends := false

	err := walkCommits(ctx, commit, s.getter(scope),
		func(hash types.Hash, _ *Commit) bool {
			descends = hash == ancestor

			return descends
		})
	if err != nil {
		return err
	}

	if !descends {
		return apperr.New(apperr.CodeFailedPrecondition,
			"docstore: commit "+commit.String()+" does not descend from "+
				ancestor.String())
	}

	return nil
}

// put stores one node; a different body already stored at the address is CodeInternal.
func (s *Store) put(
	ctx context.Context,
	scope string,
	hash types.Hash,
	body []byte,
) error {
	res, err := s.nodes.Put(ctx, types.Node{
		Body: body, Key: types.NodeKey{Scope: scope, Hash: hash},
	})
	if err != nil {
		return err
	}

	if res.Conflict {
		return apperr.New(apperr.CodeInternal,
			"docstore: node "+hash.String()+" is already stored with another body")
	}

	return nil
}

// move points a ref at to by compare-and-swap from from. Losing the race is
// CodeConflict carrying the ref's current head.
func (s *Store) move(
	ctx context.Context,
	scope, ref string,
	from, to types.Hash,
) error {
	moved, err := s.refs.Move(ctx, &types.RefMove{
		Key: types.RefKey{Scope: scope, Name: ref}, From: from, To: to,
	})
	if err != nil || moved {
		return err
	}

	current, err := s.Head(ctx, scope, ref)

	return refConflict(ref, current, err)
}

// refConflict is the CodeConflict of a compare-and-swap that found ref elsewhere:
// current is the ref's head as read, readErr the read's error. The head travels under
// DetailHead, empty when the ref does not exist; a read failure other than CodeNotFound
// is returned in its place.
func refConflict(ref string, current types.Hash, readErr error) error {
	head := ""
	if readErr == nil {
		head = current.String()
	} else if !apperr.Is(readErr, apperr.CodeNotFound) {
		return readErr
	}

	return apperr.WithDetails(
		apperr.New(apperr.CodeConflict,
			"docstore: "+ref+" moved since the version it was based on"),
		map[string]string{DetailHead: head},
	)
}

// commit reads and verifies one commit.
func (s *Store) commit(
	ctx context.Context,
	scope string,
	hash types.Hash,
) (Commit, error) {
	node, err := s.nodes.Get(ctx, types.NodeKey{Scope: scope, Hash: hash})
	if err != nil {
		return Commit{}, err
	}

	return decodeVerified(hash, node.Body)
}

// getter serves node bodies of one scope to the readers. NodeStore has no batch read,
// so one Getter call (a level of a tree, a generation of commits) fans out into one Get
// per hash, at most fetchConcurrency at a time: a level costs one round trip of
// latency, not one per node. The first failed Get cancels the rest.
func (s *Store) getter(scope string) Getter {
	return func(ctx context.Context, hashes []types.Hash) (map[types.Hash][]byte, error) {
		bodies, err := s.fetch(ctx, scope, hashes)
		if err != nil {
			return nil, err
		}

		out := make(map[types.Hash][]byte, len(hashes))
		for i, hash := range hashes {
			out[hash] = bodies[i]
		}

		return out, nil
	}
}

// fetch reads each hash's node body, in order, with at most fetchConcurrency reads in
// flight; the first failure cancels the rest.
func (s *Store) fetch(
	ctx context.Context,
	scope string,
	hashes []types.Hash,
) ([][]byte, error) {
	bodies := make([][]byte, len(hashes))
	group, gctx := errgroup.WithContext(ctx)
	group.SetLimit(fetchConcurrency)

	for i, hash := range hashes {
		group.Go(func() error {
			node, err := s.nodes.Get(gctx, types.NodeKey{Scope: scope, Hash: hash})

			bodies[i] = node.Body

			return err
		})
	}

	err := group.Wait()
	if err != nil {
		return nil, err
	}

	return bodies, nil
}
