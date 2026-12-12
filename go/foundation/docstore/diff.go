package docstore

import (
	"bytes"
	"context"
	"encoding/json"
	"maps"
	"slices"
	"strconv"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// Change is one difference between two versions of a document.
type Change struct {
	// Path locates the change from the root, dotted: a field or child by name, a list
	// element by key ("message_type[name=Widget].field") or by position ("rows[2]").
	Path string

	// Before is the node hash on the old side: for a changed field, the node that owns
	// it; for an added, removed or re-kinded child, the child itself (zero if absent).
	Before types.Hash

	// After is the node hash on the new side, with the same meaning as Before.
	After types.Hash
}

// sidesPerPair is the number of nodes in a pair.
const sidesPerPair = 2

// pair is two differing nodes at one path, queued for the next level.
type pair struct {
	// path locates the nodes.
	path string

	// before and after are the old and new node hashes.
	before, after types.Hash
}

// differ accumulates the changes of one Diff call.
type differ struct {
	// rd fetches and caches nodes.
	rd *reader

	// changes collects the differences found.
	changes []Change
}

// Diff reports how the document rooted at b differs from the one rooted at a, for any
// kind whose nodes have the package's shape. It descends only where hashes differ:
// equal roots return no changes without a fetch, a zero side is one root Change, and a
// subtree both sides share is never read. The nodes of one level are fetched in one
// Getter call (plus one for the keys of the elements that differ). Lists keyed by a
// field pair their elements by key, so an added, removed or edited element is named
// ("message_type[name=Widget]"); a keyed list that only changed order is one Change at
// the list; other lists pair by position. Changes are sorted by path. Fetch failures
// carry the reader's codes (missing CodeNotFound, mismatched CodeInternal).
func Diff(
	ctx context.Context,
	kind *Kind,
	before, after types.Hash,
	get Getter,
) ([]Change, error) {
	if before == after {
		return nil, nil
	}

	if before.IsZero() || after.IsZero() {
		return []Change{{Path: "", Before: before, After: after}}, nil
	}

	diff := &differ{rd: newReader(get, kind.Domain), changes: nil}

	err := diff.descend(ctx, &pair{path: "", before: before, after: after})
	if err != nil {
		return nil, err
	}

	slices.SortStableFunc(diff.changes, func(a, b Change) int {
		return strings.Compare(a.Path, b.Path)
	})

	return diff.changes, nil
}

// descend diffs the pair and everything below it, one level at a time.
func (d *differ) descend(ctx context.Context, root *pair) error {
	level := []pair{*root}

	for depth := 0; len(level) > 0; depth++ {
		if depth > maxDepth {
			return apperr.New(apperr.CodeInvalidInput,
				"docstore: tree nesting exceeds max depth")
		}

		var err error

		level, err = d.level(ctx, level)
		if err != nil {
			return err
		}
	}

	return nil
}

// level diffs every pair of one level and returns the pairs of the next.
func (d *differ) level(ctx context.Context, level []pair) ([]pair, error) {
	hashes := make([]types.Hash, 0, len(level)*sidesPerPair)

	for idx := range level {
		hashes = append(hashes, level[idx].before, level[idx].after)
	}

	err := d.rd.load(ctx, hashes...)
	if err != nil {
		return nil, err
	}

	var elements []types.Hash

	for idx := range level {
		elements = append(elements, d.keyedElements(&level[idx])...)
	}

	err = d.rd.load(ctx, elements...)
	if err != nil {
		return nil, err
	}

	var next []pair

	for idx := range level {
		next, err = d.compare(&level[idx], next)
		if err != nil {
			return nil, err
		}
	}

	return next, nil
}

// keyedElements lists the elements of the keyed lists of a pair that exist on one side
// only: the ones whose key must be read to pair them.
func (d *differ) keyedElements(item *pair) []types.Hash {
	left, right := d.rd.nodes[item.before], d.rd.nodes[item.after]

	var out []types.Hash

	for name, before := range left.lists {
		after, both := right.lists[name]
		if !both || listKey(&left, &right, name) == "" {
			continue
		}

		onlyBefore, onlyAfter := unmatched(before, after)

		out = append(out, onlyBefore...)
		out = append(out, onlyAfter...)
	}

	return out
}

// listKey returns the key field both nodes declare for a list, or "" for none or
// disagreement.
func listKey(left, right *node, name string) string {
	if left.keys[name] != right.keys[name] {
		return ""
	}

	return left.keys[name]
}

// unmatched returns the hashes of each list that the other does not hold.
func unmatched(before, after []types.Hash) (onlyBefore, onlyAfter []types.Hash) {
	return notIn(before, after), notIn(after, before)
}

// notIn returns the elements of list that other lacks, in order.
func notIn(list, other []types.Hash) []types.Hash {
	var out []types.Hash

	for _, hash := range list {
		if !slices.Contains(other, hash) {
			out = append(out, hash)
		}
	}

	return out
}

// compare diffs one pair of nodes, appending the pairs its children and elements
// leave for the next level.
func (d *differ) compare(item *pair, next []pair) ([]pair, error) {
	left, right := d.rd.nodes[item.before], d.rd.nodes[item.after]

	if left.kind != right.kind {
		d.add(item.path, item.before, item.after)

		return next, nil
	}

	err := d.fields(item, &left, &right)
	if err != nil {
		return nil, err
	}

	for _, name := range unionKeys(left.children, right.children) {
		next = d.child(next, joinPath(item.path, name),
			left.children[name], right.children[name])
	}

	for _, name := range unionKeys(left.lists, right.lists) {
		next = d.list(item, name, &left, &right, next)
	}

	return next, nil
}

// add records one change.
func (d *differ) add(path string, before, after types.Hash) {
	d.changes = append(d.changes, Change{Path: path, Before: before, After: after})
}

// fields records each scalar member whose value differs between the nodes.
func (d *differ) fields(item *pair, left, right *node) error {
	for _, name := range unionKeys(left.fields, right.fields) {
		before, err := json.Marshal(left.fields[name])
		if err != nil {
			return apperr.Wrap(err, apperr.CodeInvalidInput, "docstore: encode field")
		}

		after, err := json.Marshal(right.fields[name])
		if err != nil {
			return apperr.Wrap(err, apperr.CodeInvalidInput, "docstore: encode field")
		}

		if !bytes.Equal(before, after) {
			d.add(joinPath(item.path, name), item.before, item.after)
		}
	}

	return nil
}

// child diffs one child or element: equal is no change, one side absent is a change,
// and two present nodes are queued.
func (d *differ) child(next []pair, path string, before, after types.Hash) []pair {
	switch {
	case before == after:
		return next
	case before.IsZero() || after.IsZero():
		d.add(path, before, after)

		return next
	default:
		return append(next, pair{path: path, before: before, after: after})
	}
}

// list diffs one list of a pair: by key when both sides declare the same key field and
// every differing element has a usable key, else by position.
func (d *differ) list(item *pair, name string, left, right *node, next []pair) []pair {
	before, after := left.lists[name], right.lists[name]
	path := joinPath(item.path, name)

	if key := listKey(left, right, name); key != "" && len(before) > 0 && len(after) > 0 {
		if keyed, ok := d.keyed(item, path, key, before, after); ok {
			return append(next, keyed...)
		}
	}

	for i := range max(len(before), len(after)) {
		next = d.child(next, path+"["+strconv.Itoa(i)+"]", at(before, i), at(after, i))
	}

	return next
}

// at returns list[i], or the zero hash past the end.
func at(list []types.Hash, i int) types.Hash {
	if i < len(list) {
		return list[i]
	}

	return types.Hash{}
}

// keyed diffs a list by key. It reports false, recording nothing, when an element that
// differs has no usable key or repeats one.
func (d *differ) keyed(
	item *pair,
	path, key string,
	before, after []types.Hash,
) ([]pair, bool) {
	onlyBefore, onlyAfter := unmatched(before, after)

	left, okLeft := d.keyIndex(onlyBefore, key)
	right, okRight := d.keyIndex(onlyAfter, key)

	if !okLeft || !okRight {
		return nil, false
	}

	var next []pair

	for _, text := range unionKeys(left, right) {
		next = d.child(next, path+"["+key+"="+text+"]", left[text], right[text])
	}

	if !slices.Equal(notIn(before, onlyBefore), notIn(after, onlyAfter)) {
		d.add(path, item.before, item.after)
	}

	return next, true
}

// keyIndex maps each element's key text to its hash; false when one has none or two
// share one.
func (d *differ) keyIndex(hashes []types.Hash, key string) (map[string]types.Hash, bool) {
	out := make(map[string]types.Hash, len(hashes))

	for _, hash := range hashes {
		text, ok := keyText(d.rd.nodes[hash].fields[key])
		if _, dup := out[text]; !ok || dup {
			return nil, false
		}

		out[text] = hash
	}

	return out, true
}

// keyText renders a key field's value as path text; false when it has no plain form.
func keyText(value any) (string, bool) {
	var text string

	switch typed := value.(type) {
	case string:
		text = typed
	case json.Number:
		text = typed.String()
	case bool:
		text = strconv.FormatBool(typed)
	default:
		return "", false
	}

	return text, !strings.Contains(text, "]")
}

// unionKeys returns the keys of both maps, sorted.
func unionKeys[V any](a, b map[string]V) []string {
	keys := slices.Collect(maps.Keys(a))

	for name := range b {
		if _, ok := a[name]; !ok {
			keys = append(keys, name)
		}
	}

	slices.Sort(keys)

	return keys
}
