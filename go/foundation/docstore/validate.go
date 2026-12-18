package docstore

import (
	"context"

	"google.golang.org/protobuf/proto"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// SaveCheck is what a kind's ValidateSave sees of one save.
type SaveCheck struct {
	// Doc is the document being saved.
	Doc proto.Message

	// Published is the document the scope's RefPublished names, decoded; nil when the
	// scope has no published ref.
	Published proto.Message

	// Facts are the request's Facts.
	Facts map[string]string

	// Scope owns the document.
	Scope string

	// PublishedCommit is the commit RefPublished names; zero when there is none. Like
	// Published, it is as of the read, not locked for the save.
	PublishedCommit types.Hash
}

// validateSave runs the kind's ValidateSave, when it has one, over the save and the
// scope's published document, read one node at a time.
func (s *Store) validateSave(ctx context.Context, kind *Kind, req *SaveRequest) error {
	if kind.ValidateSave == nil {
		return nil
	}

	check := SaveCheck{
		Doc: req.Doc, Published: nil, Facts: req.Facts, Scope: req.Scope,
		PublishedCommit: types.Hash{},
	}

	head, err := s.Head(ctx, req.Scope, RefPublished)

	switch {
	case apperr.Is(err, apperr.CodeNotFound):
	case err != nil:
		return err
	default:
		check.Published, err = s.readSequential(ctx, kind, req.Scope, head)
		if err != nil {
			return err
		}

		check.PublishedCommit = head
	}

	return kind.ValidateSave(ctx, &check)
}

// readSequential decodes the document at commit, reading one node at a time.
func (s *Store) readSequential(
	ctx context.Context,
	kind *Kind,
	scope string,
	commit types.Hash,
) (proto.Message, error) {
	saved, err := s.commit(ctx, scope, commit)
	if err != nil {
		return nil, err
	}

	return kind.Decode(ctx, saved.Root, s.sequentialGetter(scope))
}

// sequentialGetter serves node bodies of one scope with one NodeStore read at a time,
// in order: unlike getter it never has two reads in flight, so it is safe on a
// transaction bound to a single connection.
func (s *Store) sequentialGetter(scope string) Getter {
	return func(ctx context.Context, hashes []types.Hash) (map[types.Hash][]byte, error) {
		out := make(map[types.Hash][]byte, len(hashes))

		for _, hash := range hashes {
			node, err := s.nodes.Get(ctx, types.NodeKey{Scope: scope, Hash: hash})
			if err != nil {
				return nil, err
			}

			out[hash] = node.Body
		}

		return out, nil
	}
}
