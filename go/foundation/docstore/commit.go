package docstore

import (
	"bytes"
	"context"
	"encoding/json"
	"time"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/cas"
)

// Commit is one saved version of a document. Its address is the hash EncodeCommit
// returns; a commit names its parents by that address, so history is tamper-evident.
type Commit struct {
	// At is when the version was saved, as the caller supplied it (the package has no
	// clock); it is kept in UTC.
	At time.Time

	// Meta is free-form metadata the caller attaches to the version.
	Meta map[string]string

	// Author is who saved the version.
	Author string

	// Message describes the version.
	Message string

	// Parents are the commits this one follows: none for the first version, one for a
	// save.
	Parents []types.Hash

	// Root is the hash of the document's root node.
	Root types.Hash
}

// commitWire is the JSON form of a commit body.
type commitWire struct {
	// Meta is the free-form metadata.
	Meta map[string]string `json:"meta,omitempty"`

	// Root is the document root's hex hash.
	Root string `json:"root"`

	// At is the save time, RFC 3339 in UTC.
	At string `json:"at"`

	// Author is who saved the version.
	Author string `json:"author,omitempty"`

	// Message describes the version.
	Message string `json:"message,omitempty"`

	// Parents are the parents' hex hashes.
	Parents []string `json:"parents,omitempty"`
}

// EncodeCommit returns the address of commit and its canonical body, under the
// "commit/v1" domain. A zero root is CodeInvalidInput.
func EncodeCommit(commit *Commit) (types.Hash, []byte, error) {
	if commit.Root.IsZero() {
		return types.Hash{}, nil, apperr.New(apperr.CodeInvalidInput,
			"docstore: a commit needs a document root")
	}

	wire := commitWire{
		Meta:    commit.Meta,
		Root:    commit.Root.String(),
		Author:  commit.Author,
		Message: commit.Message,
		At:      commit.At.UTC().Format(time.RFC3339Nano),
		Parents: nil,
	}

	for _, parent := range commit.Parents {
		wire.Parents = append(wire.Parents, parent.String())
	}

	raw, err := json.Marshal(wire)
	if err != nil {
		return types.Hash{}, nil, apperr.Wrap(err, apperr.CodeInvalidInput,
			"docstore: encode commit")
	}

	body, err := cas.Canonical(raw)
	if err != nil {
		return types.Hash{}, nil, err
	}

	return cas.Sum(commitDomain, body), body, nil
}

// DecodeCommit reads a commit body; anything else is CodeInvalidInput.
func DecodeCommit(body []byte) (Commit, error) {
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.DisallowUnknownFields()

	var wire commitWire

	err := dec.Decode(&wire)
	if err != nil {
		return Commit{}, apperr.Wrap(err, apperr.CodeInvalidInput,
			"docstore: invalid commit")
	}

	root, err := types.ParseHash(wire.Root)
	if err != nil {
		return Commit{}, err
	}

	parents, err := parseHashes(wire.Parents)
	if err != nil {
		return Commit{}, err
	}

	saved, err := time.Parse(time.RFC3339Nano, wire.At)
	if err != nil {
		return Commit{}, apperr.Wrap(err, apperr.CodeInvalidInput,
			"docstore: invalid commit time")
	}

	return Commit{
		At: saved.UTC(), Meta: wire.Meta, Author: wire.Author, Message: wire.Message,
		Parents: parents, Root: root,
	}, nil
}

// decodeVerified checks that body is the commit at hash, then decodes it; a body that
// does not hash to its address is CodeInternal.
func decodeVerified(hash types.Hash, body []byte) (Commit, error) {
	err := verifyBody(commitDomain, hash, body)
	if err != nil {
		return Commit{}, apperr.Wrap(err, apperr.CodeInternal,
			"docstore: commit "+hash.String()+" does not match its content")
	}

	return DecodeCommit(body)
}

// visited is one commit read by walkCommits with its address.
type visited struct {
	// commit is the verified commit.
	commit Commit

	// hash is its address.
	hash types.Hash
}

// walkCommits visits the commit at head and every ancestor, one batched read per
// generation, each verified against its address. visit returns true to stop the walk. A
// commit the getter lacks is CodeNotFound.
func walkCommits(
	ctx context.Context,
	head types.Hash,
	get Getter,
	visit func(types.Hash, *Commit) bool,
) error {
	level := []types.Hash{head}
	seen := map[types.Hash]bool{head: true}

	for len(level) > 0 {
		next, stop, err := visitGeneration(ctx, level, get, visit, seen)
		if err != nil || stop {
			return err
		}

		level = next
	}

	return nil
}

// visitGeneration reads and visits one generation and returns the parents not seen yet.
func visitGeneration(
	ctx context.Context,
	level []types.Hash,
	get Getter,
	visit func(types.Hash, *Commit) bool,
	seen map[types.Hash]bool,
) ([]types.Hash, bool, error) {
	commits, err := readGeneration(ctx, level, get)
	if err != nil {
		return nil, false, err
	}

	var next []types.Hash

	for idx := range commits {
		if visit(commits[idx].hash, &commits[idx].commit) {
			return nil, true, nil
		}

		next = append(next, unseen(commits[idx].commit.Parents, seen)...)
	}

	return next, false, nil
}

// unseen returns the hashes not in seen, and marks them seen.
func unseen(hashes []types.Hash, seen map[types.Hash]bool) []types.Hash {
	var out []types.Hash

	for _, hash := range hashes {
		if !seen[hash] {
			seen[hash] = true
			out = append(out, hash)
		}
	}

	return out
}

// readGeneration fetches and verifies the commits at hashes.
func readGeneration(
	ctx context.Context,
	hashes []types.Hash,
	get Getter,
) ([]visited, error) {
	bodies, err := get(ctx, hashes)
	if err != nil {
		return nil, err
	}

	out := make([]visited, 0, len(hashes))

	for _, hash := range hashes {
		body, ok := bodies[hash]
		if !ok {
			return nil, apperr.New(apperr.CodeNotFound,
				"docstore: commit "+hash.String()+" not found")
		}

		commit, err := decodeVerified(hash, body)
		if err != nil {
			return nil, err
		}

		out = append(out, visited{commit: commit, hash: hash})
	}

	return out, nil
}

// VerifyChain re-hashes the commit at head and every ancestor against the address that
// names it. A body that does not match is CodeInternal naming the commit, a missing one
// CodeNotFound.
func VerifyChain(ctx context.Context, head types.Hash, get Getter) error {
	return walkCommits(ctx, head, get, func(types.Hash, *Commit) bool { return false })
}
