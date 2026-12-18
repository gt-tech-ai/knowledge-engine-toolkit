package docstore

import (
	"context"
	"slices"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// rollbackWildcard ends every rollback ref pattern.
const rollbackWildcard = "*"

// MoveRollbackRef moves a rollback ref of a kind (one its RollbackRefs match) by
// compare-and-swap, from the value from to target, which may be any commit in the
// document's history: the draft head or one of its ancestors, so the ref may move
// backward. from is the value the caller read; the zero hash creates the ref, and
// from == target is a no-op move. A ref the kind's RollbackRefs do not match, RefDraft
// and RefPublished included, is CodeInvalidInput; an unknown target, or a scope with
// no draft, is CodeNotFound; a target not in the draft head's history is
// CodeFailedPrecondition; a lost race is CodeConflict carrying the ref's head under
// DetailHead. Checking the history reads the draft's commits back to target, one
// Getter call per generation (its Gets run concurrently).
func (s *Store) MoveRollbackRef(
	ctx context.Context,
	scope, kind, ref string,
	from, target types.Hash,
) error {
	registered, err := s.registry.Kind(kind)
	if err != nil {
		return err
	}

	if !registered.rollbackRef(ref) {
		return apperr.New(apperr.CodeInvalidInput,
			"docstore: kind "+kind+" has no rollback ref "+ref)
	}

	_, err = s.commit(ctx, scope, target)
	if err != nil {
		return err
	}

	draft, err := s.Head(ctx, scope, RefDraft)
	if err != nil {
		return err
	}

	err = s.requireDescendant(ctx, scope, draft, target)
	if err != nil {
		return err
	}

	return s.move(ctx, scope, ref, from, target)
}

// rollbackRef reports whether one of the kind's RollbackRefs matches name.
func (k *Kind) rollbackRef(name string) bool {
	return slices.ContainsFunc(k.RollbackRefs, func(pattern string) bool {
		return matchRollback(pattern, name)
	})
}

// checkRollbackRefs refuses, with CodeInvalidInput, a rollback ref pattern that has no
// trailing "*", an empty prefix or a second "*", or that matches RefDraft, RefPublished
// or one of the kind's Refs.
func checkRollbackRefs(kind *Kind) error {
	for _, pattern := range kind.RollbackRefs {
		prefix, wild := strings.CutSuffix(pattern, rollbackWildcard)
		covers := func(ref string) bool { return matchRollback(pattern, ref) }

		if !wild || prefix == "" || strings.Contains(prefix, rollbackWildcard) ||
			covers(RefDraft) || covers(RefPublished) ||
			slices.ContainsFunc(kind.Refs, covers) {
			return apperr.New(apperr.CodeInvalidInput,
				"docstore: kind "+kind.Name+" declares an unusable rollback ref")
		}
	}

	return nil
}

// matchRollback reports whether pattern ("<prefix>*") matches name: name starts with
// the prefix and has at least one more byte.
func matchRollback(pattern, name string) bool {
	prefix, wild := strings.CutSuffix(pattern, rollbackWildcard)

	return wild && len(name) > len(prefix) && strings.HasPrefix(name, prefix)
}
