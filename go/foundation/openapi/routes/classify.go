package routes

import (
	"fmt"
	"regexp"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

// Role is the JSON:API operation role a REST RPC is classified into. It is the
// single notion of "what kind of operation is this" that the OpenAPI/TS-client
// generator, the runtime middleware and the completeness gate all consume, so the
// three never re-derive it separately.
type Role string

// The JSON:API operation roles. Every REST RPC classifies into exactly one.
const (
	// RoleList is a collection read: GET returning data[] + pagination.
	RoleList Role = "LIST"
	// RoleGetOne is a single-resource read: GET on a specific instance (trailing
	// {id}) or a singleton (e.g. /me).
	RoleGetOne Role = "GET_ONE"
	// RoleCreate is a resource creation: POST returning the created resource(s)
	// (a single resource, or a collection for a bulk create).
	RoleCreate Role = "CREATE"
	// RoleUpdate is a resource replacement/patch: PUT or PATCH.
	RoleUpdate Role = "UPDATE"
	// RoleDelete is a resource deletion: DELETE (204, no body).
	RoleDelete Role = "DELETE"
	// RoleAction is a non-CRUD operation: meta-only, or a POST whose
	// resource-shaped response is semantically an action (via the marker).
	RoleAction Role = "ACTION"
)

// Binding is the minimal, descriptor-free seam Classify operates over: the HTTP
// binding plus the response's JSON:API resource keys and the optional action
// marker. Keeping Classify pure over this struct (rather than over protoreflect
// descriptors) is what lets the route-table generator and the completeness gate
// share one classifier and unit-test it without a FileDescriptorSet. The
// descriptor → Binding extraction is the walk in walk.go.
type Binding struct {
	// RPC is the fully-qualified method name (e.g.
	// "library.v1.BookService.GetBook"), used only in error messages.
	RPC string
	// HTTPMethod is the binding's verb (GET/POST/PUT/PATCH/DELETE). Compared
	// case-insensitively.
	HTTPMethod string
	// PathTemplate is the raw google.api.http path template, base path included
	// and no trailing slash (e.g. "/v1/libraries/{library_id}/books").
	PathTemplate string
	// SingleKey is the response's single-resource key from (jsonapi.v1.resource);
	// empty when the response carries no single resource.
	SingleKey string
	// CollectionKey is the response's collection key from (jsonapi.v1.resource);
	// empty when the response carries no collection. SingleKey and CollectionKey
	// both empty means the response carries no resource shape.
	CollectionKey string
	// Action is the (jsonapi.v1.operation){action} marker: it forces a POST with
	// a resource-shaped response to classify as ACTION rather than CREATE.
	Action bool
}

// slash separates the segments of a path template.
const slash = "/"

// pathParamSegment matches a single path-template segment that is a bare
// parameter capture, e.g. "{book_id}". It anchors the whole segment and
// forbids inner braces so only a lone "{name}" matches (not a literal segment
// that merely contains braces).
var pathParamSegment = regexp.MustCompile(`^\{[^/{}]+\}$`)

// pathEndsInParam reports whether a path template's last non-empty,
// "/"-delimited segment is a parameter capture (e.g. ".../books/{book_id}"
// is true; ".../books", ".../confirm", ".../me" are false). This is the
// discriminator between an instance operation (GET_ONE) and a collection
// operation, and — for POST — between a create on a collection path and an
// ambiguous specific-instance POST.
func pathEndsInParam(pathTemplate string) bool {
	trimmed := strings.TrimRight(pathTemplate, slash)
	last := trimmed[strings.LastIndex(trimmed, slash)+1:]

	return pathParamSegment.MatchString(last)
}

// Classify derives the JSON:API Role of a REST RPC from its Binding, or returns
// a coded error (apperr.CodeInvalidInput) naming the RPC when the operation is
// unclassifiable — never a silent default. Derivation:
//
//   - DELETE                                              → DELETE
//   - PUT / PATCH                                         → UPDATE
//   - GET + trailing {id}                                 → GET_ONE
//   - GET + collection key                                → LIST
//   - GET + single key (no trailing id, singleton e.g. /me) → GET_ONE
//   - POST + action marker                                → ACTION
//   - POST + resource response + not a trailing-{id} path → CREATE
//   - anything else (a bare POST with no resource and no marker, a POST that
//     returns a resource on a trailing-{id} path without the action marker, or
//     an unhandled method) → error
//
// A POST returning a resource on a specific-instance path is intentionally an
// error: it is ambiguous between an idempotent create and an instance action, so
// the author must add the (jsonapi.v1.operation){action} marker or restructure.
// b must not be nil.
func Classify(b *Binding) (Role, error) {
	role := roleForMethod(b)
	if role == "" {
		return "", unclassifiable(b)
	}

	return role, nil
}

// roleForMethod dispatches on the HTTP verb; "" means no role applies, which keeps
// the single error path in Classify.
func roleForMethod(binding *Binding) Role {
	switch strings.ToUpper(binding.HTTPMethod) {
	case "DELETE":
		return RoleDelete
	case "PUT", "PATCH":
		return RoleUpdate
	case "GET":
		return roleForGet(binding)
	case "POST":
		return roleForPost(binding)
	default:
		return ""
	}
}

// roleForGet separates fetching one resource from listing a collection; a trailing
// path parameter wins over the response keys.
func roleForGet(binding *Binding) Role {
	switch {
	case pathEndsInParam(binding.PathTemplate):
		return RoleGetOne
	case binding.CollectionKey != "":
		return RoleList
	case binding.SingleKey != "":
		return RoleGetOne
	default:
		return ""
	}
}

// roleForPost separates an action from a create; a resource returned on a
// specific-instance path is left unclassified because it is ambiguous.
func roleForPost(binding *Binding) Role {
	hasResource := binding.SingleKey != "" || binding.CollectionKey != ""

	switch {
	case binding.Action:
		return RoleAction
	case hasResource && !pathEndsInParam(binding.PathTemplate):
		return RoleCreate
	default:
		return ""
	}
}

// unclassifiable builds the coded, RPC-naming error Classify returns when it
// cannot derive a role. The message names the RPC, method, and path so the
// generator/gate failure points at the exact contract to fix.
func unclassifiable(b *Binding) error {
	return apperr.InvalidInput(fmt.Sprintf(
		"cannot classify JSON:API role for RPC %q (method=%s path=%s): "+
			"needs a resource response or a (jsonapi.v1.operation){action} marker",
		b.RPC, b.HTTPMethod, b.PathTemplate,
	))
}
