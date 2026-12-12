package docstore

import (
	"context"
	"encoding/json"
	"strconv"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/cas"
)

// Page selects one page of a history.
type Page struct {
	// After is the cursor of the previous page, the zero hash for the first.
	After types.Hash

	// Limit is the page size; zero or negative means 50, and 1000 is the most.
	Limit int
}

// size returns the page size to use.
func (p Page) size() int {
	switch {
	case p.Limit <= 0:
		return defaultPageLimit
	case p.Limit > maxPageLimit:
		return maxPageLimit
	default:
		return p.Limit
	}
}

// History lists the commits from head back along first parents, newest first, one page
// at a time. The second result is the cursor for the next page (Page.After), the zero
// hash when the history ends. A commit's own address is EncodeCommit's hash.
func (s *Store) History(
	ctx context.Context,
	scope string,
	head types.Hash,
	page Page,
) ([]Commit, types.Hash, error) {
	next, err := s.resume(ctx, scope, head, page.After)
	if err != nil {
		return nil, types.Hash{}, err
	}

	var (
		out  []Commit
		last types.Hash
	)

	for len(out) < page.size() && !next.IsZero() {
		commit, err := s.commit(ctx, scope, next)
		if err != nil {
			return nil, types.Hash{}, err
		}

		out = append(out, commit)
		last, next = next, firstParent(&commit)
	}

	if next.IsZero() {
		return out, types.Hash{}, nil
	}

	return out, last, nil
}

// firstParent returns a commit's first parent, the zero hash for the first commit.
func firstParent(commit *Commit) types.Hash {
	if len(commit.Parents) == 0 {
		return types.Hash{}
	}

	return commit.Parents[0]
}

// resume returns the commit a page starts at: head for the first page, else the first
// parent of the cursor (the zero hash when the history has ended).
func (s *Store) resume(
	ctx context.Context,
	scope string,
	head, after types.Hash,
) (types.Hash, error) {
	if after.IsZero() {
		return head, nil
	}

	cursor, err := s.commit(ctx, scope, after)
	if err != nil {
		return types.Hash{}, err
	}

	return firstParent(&cursor), nil
}

// step is one segment of a document path.
type step struct {
	// name is the child, list or field the segment names.
	name string

	// key and value select a list element by its key field; set when keyed.
	key, value string

	// index selects a list element by position; set when indexed.
	index int

	// keyed and indexed say which selector the segment carries.
	keyed, indexed bool
}

// parsePath reads a path as Diff writes it: dot-separated names, each optionally
// followed by [key=value] or [index]. Anything else is CodeInvalidInput.
func parsePath(path string) ([]step, error) {
	var steps []step

	rest := path

	for first := true; first || rest != ""; first = false {
		var seg step

		var err error

		seg, rest, err = parseStep(rest)
		if err != nil {
			return nil, apperr.Wrap(err, apperr.CodeInvalidInput,
				"docstore: invalid path "+path)
		}

		steps = append(steps, seg)
	}

	return steps, nil
}

// parseStep reads one segment off the front of rest and returns what follows it, past
// the separating dot.
func parseStep(rest string) (step, string, error) {
	end := strings.IndexAny(rest, pathSep+"[")
	if end < 0 {
		end = len(rest)
	}

	seg := step{
		name: rest[:end], key: "", value: "", index: 0, keyed: false, indexed: false,
	}

	rest = rest[end:]

	if seg.name == "" {
		return step{}, "", errBadPath("empty segment")
	}

	var err error

	seg, rest, err = parseSelector(seg, rest)
	if err != nil {
		return step{}, "", err
	}

	if rest == "" {
		return seg, "", nil
	}

	if !strings.HasPrefix(rest, pathSep) || rest == pathSep {
		return step{}, "", errBadPath("bad separator")
	}

	return seg, rest[len(pathSep):], nil
}

// parseSelector reads an optional [key=value] or [index] off the front of rest.
func parseSelector(seg step, rest string) (step, string, error) {
	if !strings.HasPrefix(rest, "[") {
		return seg, rest, nil
	}

	closing := strings.IndexByte(rest, ']')
	if closing < 0 {
		return step{}, "", errBadPath("unclosed bracket")
	}

	inner := rest[1:closing]

	rest = rest[closing+1:]

	key, value, keyed := strings.Cut(inner, "=")
	if keyed {
		seg.key, seg.value, seg.keyed = key, value, true

		return seg, rest, nil
	}

	index, err := strconv.Atoi(inner)
	if err != nil || index < 0 {
		return step{}, "", errBadPath("bad index")
	}

	seg.index, seg.indexed = index, true

	return seg, rest, nil
}

// errBadPath is the error for a malformed path.
func errBadPath(why string) error {
	return apperr.New(apperr.CodeInvalidInput, why)
}

// resolve returns the hash that stands for the path in the document at root: the hash
// of the node a path of children and list elements reaches, or, for a path ending at a
// scalar member or a whole list, the hash of that member's canonical value. The second
// result is false when the path does not exist in the document.
func (r *reader) resolve(
	ctx context.Context,
	root types.Hash,
	steps []step,
) (types.Hash, bool, error) {
	current := root

	for idx := range steps {
		err := r.load(ctx, current)
		if err != nil {
			return types.Hash{}, false, err
		}

		reached, err := r.step(ctx, r.nodes[current], &steps[idx])
		if err != nil || !reached.found || (!reached.isNode && idx < len(steps)-1) {
			return types.Hash{}, false, err
		}

		current = reached.hash
	}

	return current, true, nil
}

// reached is where a path segment leads.
type reached struct {
	// hash is the node reached, or the hash of the member value for a non-node.
	hash types.Hash

	// found is false when the segment names nothing.
	found bool

	// isNode is true when hash is a node, false for a scalar member or a whole list.
	isNode bool
}

// miss is the result of a segment that names nothing.
func miss() reached {
	return reached{hash: types.Hash{}, found: false, isNode: false}
}

// atNode is the result of a segment that reaches a node.
func atNode(hash types.Hash) reached {
	return reached{hash: hash, found: true, isNode: true}
}

// step follows one segment from a node.
func (r *reader) step(ctx context.Context, from node, seg *step) (reached, error) {
	switch {
	case seg.keyed:
		return r.keyedStep(ctx, from.lists[seg.name], seg)
	case seg.indexed:
		if list := from.lists[seg.name]; seg.index < len(list) {
			return atNode(list[seg.index]), nil
		}

		return miss(), nil
	default:
		return r.namedStep(from, seg.name)
	}
}

// keyedStep finds the element of list whose key field has the segment's value; it
// reads the list's elements, which a walk over many commits shares through the cache.
func (r *reader) keyedStep(
	ctx context.Context,
	list []types.Hash,
	seg *step,
) (reached, error) {
	err := r.load(ctx, list...)
	if err != nil {
		return miss(), err
	}

	for _, hash := range list {
		if text, ok := keyText(r.nodes[hash].fields[seg.key]); ok && text == seg.value {
			return atNode(hash), nil
		}
	}

	return miss(), nil
}

// namedStep follows a child by name, or addresses a scalar member or a whole list.
func (r *reader) namedStep(from node, name string) (reached, error) {
	if child, ok := from.children[name]; ok {
		return atNode(child), nil
	}

	if value, ok := from.fields[name]; ok {
		return r.valueAt(value)
	}

	if list, ok := from.lists[name]; ok {
		return r.valueAt(list)
	}

	return miss(), nil
}

// valueAt addresses a member value by its canonical JSON, so a path ending at a scalar
// or a list has a hash that changes exactly when the member does.
func (r *reader) valueAt(value any) (reached, error) {
	raw, err := json.Marshal(value)
	if err != nil {
		return miss(), apperr.Wrap(err, apperr.CodeInvalidInput,
			"docstore: encode member")
	}

	canonical, err := cas.Canonical(raw)
	if err != nil {
		return miss(), err
	}

	return reached{hash: cas.Sum(r.domain, canonical), found: true, isNode: false}, nil
}

// PathHistory lists the commits, newest first along first parents from head, at which
// the document's path changed: its hash differs from the first parent's, or the commit
// introduced it. The walk stops at the first commit that lacks the path, so a path that
// was removed and re-added lists only its latest life. path is a Diff path
// ("message_type[name=Widget].field"; "" is the whole document). The second result is
// the next page's cursor, the zero hash at the end. Each commit costs one document
// walk down the path: a keyed list element is found by reading the list's elements, and
// elements shared between commits are read once per call.
func (s *Store) PathHistory(
	ctx context.Context,
	scope, kind string,
	head types.Hash,
	path string,
	page Page,
) ([]Commit, types.Hash, error) {
	registered, err := s.registry.Kind(kind)
	if err != nil {
		return nil, types.Hash{}, err
	}

	var steps []step

	if path != "" {
		steps, err = parsePath(path)
		if err != nil {
			return nil, types.Hash{}, err
		}
	}

	walk := &pathWalk{
		store: s, scope: scope, steps: steps,
		reader: newReader(s.getter(scope), registered.Domain),
	}

	return walk.run(ctx, head, page)
}

// pathWalk is one PathHistory call.
type pathWalk struct {
	// store reads the commits.
	store *Store

	// reader reads the nodes, sharing its cache across the commits.
	reader *reader

	// scope owns the document.
	scope string

	// steps is the parsed path.
	steps []step
}

// visit is a commit on the walk with the hash of the path in it.
type visit struct {
	// commit is the commit.
	commit Commit

	// hash is the commit's address.
	hash types.Hash

	// path is the hash of the path in the commit's document.
	path types.Hash

	// found is false when the commit lacks the path.
	found bool
}

// load reads a commit and resolves the path in it.
func (w *pathWalk) load(ctx context.Context, hash types.Hash) (*visit, error) {
	commit, err := w.store.commit(ctx, w.scope, hash)
	if err != nil {
		return nil, err
	}

	path, found, err := w.reader.resolve(ctx, commit.Root, w.steps)
	if err != nil {
		return nil, err
	}

	return &visit{commit: commit, hash: hash, path: path, found: found}, nil
}

// examine loads the first parent of current and reports whether current changed the
// path: it has no parent, its parent lacks the path, or the path's hash differs. The
// returned parent is nil when the walk ends there.
func (w *pathWalk) examine(ctx context.Context, current *visit) (bool, *visit, error) {
	if len(current.commit.Parents) == 0 {
		return true, nil, nil
	}

	parent, err := w.load(ctx, current.commit.Parents[0])
	if err != nil {
		return false, nil, err
	}

	if !parent.found {
		return true, nil, nil
	}

	return parent.path != current.path, parent, nil
}

// pageStart returns the commit a page begins at: head, or the previous page's cursor.
func pageStart(head types.Hash, page Page) types.Hash {
	if page.After.IsZero() {
		return head
	}

	return page.After
}

// run walks the first-parent chain from head, or from the previous page's cursor.
func (w *pathWalk) run(
	ctx context.Context,
	head types.Hash,
	page Page,
) ([]Commit, types.Hash, error) {
	from := pageStart(head, page)
	if from.IsZero() {
		return nil, types.Hash{}, nil
	}

	current, err := w.load(ctx, from)
	if err != nil || !current.found {
		return nil, types.Hash{}, err
	}

	out, cursor, err := w.collect(ctx, current, page.After, page.size())
	if err != nil {
		return nil, types.Hash{}, err
	}

	if len(out) >= page.size() {
		return out, cursor, nil
	}

	return out, types.Hash{}, nil
}

// collect lists up to limit commits that changed the path, walking first parents from
// current; listed is the cursor the previous page ended at, which is not listed again.
// The cursor is nextCursor's: the last commit examined, or the zero hash when the walk
// ended there (the root, or a commit whose parent lacks the path), so a full last page
// still ends.
func (w *pathWalk) collect(
	ctx context.Context,
	current *visit,
	listed types.Hash,
	limit int,
) ([]Commit, types.Hash, error) {
	var (
		out    []Commit
		cursor types.Hash
	)

	for current != nil && len(out) < limit {
		changed, parent, err := w.examine(ctx, current)
		if err != nil {
			return nil, types.Hash{}, err
		}

		if changed && current.hash != listed {
			out = append(out, current.commit)
		}

		cursor, current = current.hash, parent
	}

	return out, nextCursor(current, cursor), nil
}

// nextCursor returns the cursor a walk leaves: the last commit examined, or the zero
// hash when the walk ended (current is nil).
func nextCursor(current *visit, last types.Hash) types.Hash {
	if current == nil {
		return types.Hash{}
	}

	return last
}
