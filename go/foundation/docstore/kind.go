package docstore

import (
	"bytes"
	"context"
	"encoding/json"
	"sync"

	"google.golang.org/protobuf/proto"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/cas"
)

// SplitField names a repeated message field that a proto kind stores as child nodes,
// one per element, instead of inline.
type SplitField struct {
	// Path is the field's dotted name from the document root; a nested path
	// ("message_type.field") needs every repeated field on the way to be split too.
	Path string

	// Key names a scalar field of the element that pairs elements across versions in
	// Diff and PathHistory ("message_type[name=Widget]"); empty pairs by position.
	Key string
}

// Tree is an encoded document: every distinct node body by hash, and the root's hash.
type Tree struct {
	// Bodies holds each node's canonical body by its hash.
	Bodies map[types.Hash][]byte

	// Root is the hash of the document's root node.
	Root types.Hash
}

// Getter fetches node bodies by hash in one call (Store's own fans the call out into
// concurrent NodeStore reads). A hash it cannot serve is absent from the result (the
// reader reports CodeNotFound); an error is a failed fetch.
type Getter func(ctx context.Context, hashes []types.Hash) (map[types.Hash][]byte, error)

// Kind is one document format: how to encode a document into nodes and back. Its
// members are functions, so a kind is data a registry holds, not a new interface.
type Kind struct {
	// Encode splits a document into nodes. It refuses a document of another type with
	// CodeInvalidInput.
	Encode func(proto.Message) (Tree, error)

	// Decode rebuilds the document rooted at a hash, reading through the Getter and
	// verifying every node it reads.
	Decode func(context.Context, types.Hash, Getter) (proto.Message, error)

	// Validate checks a document before it is saved; nil accepts every document.
	Validate func(proto.Message) error

	// ValidateSave checks a save against the published document and the facts the
	// caller supplied (SaveCheck); nil accepts every save. Save runs it after Validate
	// and before anything is written; its error is returned unchanged, code and
	// details included, and nothing is written. Only a kind that sets it pays for the
	// published read, which goes one node at a time (see Store.Save). The published
	// document is as of that read: a Publish between the read and the draft's move goes
	// unseen, so a rule that must hold against one needs the caller to serialize Save
	// and Publish on the scope.
	ValidateSave func(ctx context.Context, check *SaveCheck) error

	// Name is the kind's registry key.
	Name string

	// Domain prefixes every node hash of the kind; its version changes only with the
	// encoding.
	Domain types.Domain

	// Refs names the refs besides RefPublished that Publish may move for this kind,
	// forward only.
	Refs []string

	// RollbackRefs names the refs, by pattern, that MoveRollbackRef may move to any
	// commit in the document's history, backward included. A pattern is a non-empty
	// prefix followed by "*", which matches any non-empty remainder, "/" included
	// ("pin/*" matches "pin/eu/prod"). RefDraft, RefPublished and Refs stay forward
	// only: no pattern may match them.
	RollbackRefs []string
}

// Registry holds the kinds a Store can save and read, by name.
type Registry struct {
	// kinds maps each kind's name to it.
	kinds map[string]Kind

	// mu guards kinds: kinds register at boot and are read from every request.
	mu sync.RWMutex
}

// NewRegistry returns an empty registry.
func NewRegistry() *Registry {
	return &Registry{kinds: map[string]Kind{}, mu: sync.RWMutex{}}
}

// Register adds a kind. A kind with no name, Encode or Decode, an invalid domain, a
// declared ref that is empty or RefDraft, an unusable rollback ref pattern (see
// Kind.RollbackRefs: one that matches RefDraft, RefPublished or a declared ref
// included), and a name already registered, are CodeInvalidInput.
func (r *Registry) Register(kind *Kind) error {
	switch {
	case kind.Name == "" || kind.Encode == nil || kind.Decode == nil:
		return apperr.New(apperr.CodeInvalidInput,
			"docstore: a kind needs a name, Encode and Decode")
	case kind.Domain.Validate() != nil:
		return apperr.New(apperr.CodeInvalidInput,
			"docstore: kind "+kind.Name+" has an invalid domain")
	}

	err := checkRefs(kind)
	if err != nil {
		return err
	}

	r.mu.Lock()
	defer r.mu.Unlock()

	if _, taken := r.kinds[kind.Name]; taken {
		return apperr.New(apperr.CodeInvalidInput,
			"docstore: kind "+kind.Name+" is already registered")
	}

	r.kinds[kind.Name] = *kind

	return nil
}

// checkRefs refuses, with CodeInvalidInput, a declared ref that is empty or RefDraft,
// and an unusable rollback ref pattern.
func checkRefs(kind *Kind) error {
	for _, ref := range kind.Refs {
		if ref == "" || ref == RefDraft {
			return apperr.New(apperr.CodeInvalidInput,
				"docstore: kind "+kind.Name+" declares an unusable ref")
		}
	}

	return checkRollbackRefs(kind)
}

// Kind returns the kind registered under name, or CodeNotFound.
func (r *Registry) Kind(name string) (Kind, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()

	kind, ok := r.kinds[name]
	if !ok {
		return Kind{}, apperr.New(apperr.CodeNotFound,
			"docstore: no kind named "+name)
	}

	return kind, nil
}

// TreeGetter serves a Getter from the bodies of t, the way a node store would.
func TreeGetter(t Tree) Getter {
	return func(_ context.Context, hashes []types.Hash) (map[types.Hash][]byte, error) {
		out := make(map[types.Hash][]byte, len(hashes))

		for _, hash := range hashes {
			if body, ok := t.Bodies[hash]; ok {
				out[hash] = body
			}
		}

		return out, nil
	}
}

// nodeWire is the JSON form of a node body.
type nodeWire struct {
	// Fields are the scalar members.
	Fields map[string]any `json:"fields,omitempty"`

	// Children maps each singular child to its hex hash.
	Children map[string]string `json:"children,omitempty"`

	// Lists maps each repeated child to its hex hashes in order.
	Lists map[string][]string `json:"lists,omitempty"`

	// Keys maps a list to the field that keys its elements.
	Keys map[string]string `json:"keys,omitempty"`

	// Kind names the struct a node encodes, for kinds that tag nodes with one.
	Kind string `json:"kind,omitempty"`
}

// node is a parsed node body.
type node struct {
	// fields are the scalar members; numbers are json.Number.
	fields map[string]any

	// children are the singular children by name.
	children map[string]types.Hash

	// lists are the repeated children by name, in order.
	lists map[string][]types.Hash

	// keys name each keyed list's key field.
	keys map[string]string

	// kind is the node's struct tag, empty when the kind has none.
	kind string
}

// parseNode reads a node body; anything that is not a node is CodeInvalidInput.
func parseNode(body []byte) (node, error) {
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.UseNumber()
	dec.DisallowUnknownFields()

	var wire nodeWire

	err := dec.Decode(&wire)
	if err != nil {
		return node{}, apperr.Wrap(err, apperr.CodeInvalidInput, "docstore: invalid node")
	}

	out := node{
		fields: wire.Fields, keys: wire.Keys, kind: wire.Kind,
		children: make(map[string]types.Hash, len(wire.Children)),
		lists:    make(map[string][]types.Hash, len(wire.Lists)),
	}

	for name, text := range wire.Children {
		out.children[name], err = types.ParseHash(text)
		if err != nil {
			return node{}, err
		}
	}

	for name, texts := range wire.Lists {
		out.lists[name], err = parseHashes(texts)
		if err != nil {
			return node{}, err
		}
	}

	return out, nil
}

// parseHashes parses hex hashes in order.
func parseHashes(texts []string) ([]types.Hash, error) {
	out := make([]types.Hash, 0, len(texts))

	for _, text := range texts {
		hash, err := types.ParseHash(text)
		if err != nil {
			return nil, err
		}

		out = append(out, hash)
	}

	return out, nil
}

// reader fetches, verifies, parses and caches the nodes of one kind through a Getter,
// one batched call per request for the hashes it does not hold yet.
type reader struct {
	// get fetches bodies.
	get Getter

	// bodies caches each verified body.
	bodies map[types.Hash][]byte

	// nodes caches each parsed node.
	nodes map[types.Hash]node

	// domain is the kind's hash domain, checked against every body.
	domain types.Domain
}

// newReader returns a reader over get for nodes of domain.
func newReader(get Getter, domain types.Domain) *reader {
	return &reader{
		get: get, domain: domain,
		bodies: map[types.Hash][]byte{}, nodes: map[types.Hash]node{},
	}
}

// missing returns the distinct non-zero hashes the reader does not hold yet.
func (r *reader) missing(hashes []types.Hash) []types.Hash {
	var need []types.Hash

	seen := map[types.Hash]bool{}

	for _, hash := range hashes {
		if _, cached := r.nodes[hash]; !cached && !hash.IsZero() && !seen[hash] {
			seen[hash] = true
			need = append(need, hash)
		}
	}

	return need
}

// load makes every non-zero hash available: the ones not cached are fetched in one
// call. A hash the getter lacks is CodeNotFound, a body that does not hash to its
// address CodeInternal, one that is not a node CodeInvalidInput.
func (r *reader) load(ctx context.Context, hashes ...types.Hash) error {
	need := r.missing(hashes)
	if len(need) == 0 {
		return nil
	}

	got, err := r.get(ctx, need)
	if err != nil {
		return err
	}

	for _, hash := range need {
		body, ok := got[hash]
		if !ok {
			return apperr.New(apperr.CodeNotFound,
				"docstore: node "+hash.String()+" not found")
		}

		err = r.admit(hash, body)
		if err != nil {
			return err
		}
	}

	return nil
}

// admit verifies a fetched body against its address, parses it and caches it.
func (r *reader) admit(hash types.Hash, body []byte) error {
	err := verifyBody(r.domain, hash, body)
	if err != nil {
		return err
	}

	parsed, err := parseNode(body)
	if err != nil {
		return err
	}

	r.bodies[hash], r.nodes[hash] = body, parsed

	return nil
}

// verifyBody checks that body hashes to hash under domain; a mismatch is CodeInternal.
func verifyBody(domain types.Domain, hash types.Hash, body []byte) error {
	if cas.Sum(domain, body) != hash {
		return apperr.New(apperr.CodeInternal,
			"docstore: node "+hash.String()+" does not match its content")
	}

	return nil
}

// loadTree loads every node under root, one batched call per level.
func (r *reader) loadTree(ctx context.Context, root types.Hash) error {
	level := []types.Hash{root}
	seen := map[types.Hash]bool{root: true}

	for depth := 0; len(level) > 0; depth++ {
		if depth > maxDepth {
			return apperr.New(apperr.CodeInvalidInput,
				"docstore: tree nesting exceeds max depth")
		}

		err := r.load(ctx, level...)
		if err != nil {
			return err
		}

		level = r.unseenChildren(level, seen)
	}

	return nil
}

// unseenChildren returns the children of the loaded nodes that seen does not hold, and
// marks them seen.
func (r *reader) unseenChildren(
	level []types.Hash,
	seen map[types.Hash]bool,
) []types.Hash {
	var next []types.Hash

	for _, hash := range level {
		for _, child := range childHashes(r.nodes[hash]) {
			if !seen[child] {
				seen[child] = true
				next = append(next, child)
			}
		}
	}

	return next
}

// childHashes lists the non-zero hashes a node references.
func childHashes(current node) []types.Hash {
	var out []types.Hash

	for _, hash := range current.children {
		out = append(out, hash)
	}

	for _, hashes := range current.lists {
		out = append(out, hashes...)
	}

	return out
}
