package connector

import (
	"context"
	"fmt"
	"io"
	"time"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// AsContentSource presents src, a listing-only ConnectorSource, as a ContentSource, so
// a sync engine can read every kind through Changes before the existing kinds
// implement it. Each listed object is an upsert with no ACL (these kinds expose none:
// their content is the workspace's), the listing token is the cursor, and the page
// has more when the token is not empty. It is temporary: it goes once every kind
// implements ContentSource itself.
func AsContentSource(src interfaces.ConnectorSource) interfaces.ContentSource {
	return &listingSource{listing: src}
}

// listingSource is the ContentSource over a ConnectorSource's ListPage.
type listingSource struct {
	// listing is the wrapped source.
	listing interfaces.ConnectorSource
}

// TestConnection probes the wrapped source.
func (s *listingSource) TestConnection(ctx context.Context) (int, error) {
	return s.listing.TestConnection(ctx)
}

// Changes lists the page after cursor and returns each object as an upsert; an
// object whose LastModified is set but not RFC 3339 is CodeInternal naming its key. A
// listing failure is returned as the wrapped source coded it.
func (s *listingSource) Changes(
	ctx context.Context,
	cursor types.Cursor,
	limit int,
) (types.ChangePage, error) {
	objects, next, err := s.listing.ListPage(ctx, string(cursor), limit)
	if err != nil {
		return types.ChangePage{}, err
	}

	changes := make([]types.Change, 0, len(objects))

	for i := range objects {
		item, err := itemOf(&objects[i])
		if err != nil {
			return types.ChangePage{}, err
		}

		changes = append(changes, types.Change{
			Item: item, ACL: nil, Kind: types.ChangeUpsert, Ref: item.Ref,
		})
	}

	return types.ChangePage{
		Changes:    changes,
		NextCursor: types.Cursor(next),
		HasMore:    next != "",
	}, nil
}

// Fetch is CodeInvalidInput: a listing-only kind reads no bodies (the sync pipeline
// reads them from the store).
func (*listingSource) Fetch(context.Context, types.ItemRef) (io.ReadCloser, error) {
	return nil, apperr.New(
		apperr.CodeInvalidInput,
		"connector: a listing-only source reads no bodies; the sync pipeline does",
	)
}

// Permissions is CodeInvalidInput: a listing-only kind exposes no ACL (its content is
// the workspace's).
func (*listingSource) Permissions(context.Context, types.ItemRef) (types.ACL, error) {
	return types.ACL{}, apperr.New(
		apperr.CodeInvalidInput,
		"connector: a listing-only source exposes no permissions; access is the workspace's",
	)
}

// itemOf maps a listed object to an item: the key is its ref and name, the ETag its
// version; an empty LastModified is the zero time, one that is not RFC 3339 is
// CodeInternal naming the key.
func itemOf(obj *interfaces.StorageObject) (*types.Item, error) {
	var modified time.Time

	if obj.LastModified != "" {
		parsed, err := time.Parse(time.RFC3339, obj.LastModified)
		if err != nil {
			return nil, apperr.Wrap(err, apperr.CodeInternal, fmt.Sprintf(
				"connector: key %q: bad LastModified %q", obj.Key, obj.LastModified,
			))
		}

		modified = parsed
	}

	return &types.Item{
		Modified:    modified,
		Ref:         types.ItemRef(obj.Key),
		Name:        obj.Key,
		ContentType: obj.ContentType,
		Version:     obj.ETag,
		Revision:    obj.Revision,
		Size:        obj.Size,
	}, nil
}
