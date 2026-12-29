package routes

import (
	"cmp"
	"fmt"
	"slices"
	"strings"

	"google.golang.org/genproto/googleapis/api/annotations"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/reflect/protoreflect"
	"google.golang.org/protobuf/reflect/protoregistry"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
)

// RouteEntry is one operation-keyed row of the generated route table: a single
// REST binding (method + path) tagged with the JSON:API Role it classifies into
// and the response's resource keys. It is the single generated contract that
// drives the per-operation OpenAPI envelope, the runtime middleware and the
// completeness gate, so the three never re-derive it separately.
type RouteEntry struct {
	// Method is the binding's HTTP verb (GET/POST/PUT/PATCH/DELETE), upper-cased.
	Method string
	// PathTemplate is the raw google.api.http path template for this binding,
	// base path included (e.g. "/v1/libraries/{library_id}/books").
	PathTemplate string
	// Role is the JSON:API operation role this binding classifies into (see
	// Classify).
	Role Role
	// ResourceType is the response's JSON:API `data.type` value; empty when the
	// response carries no resource.
	ResourceType string
	// SingleKey is the response property holding one resource; empty for
	// collection-only or resource-less responses.
	SingleKey string
	// CollectionKey is the response property holding a resource list; empty for
	// single-only or resource-less responses.
	CollectionKey string
	// PaginationKey is the response property holding pagination metadata;
	// carried for fidelity but inert (the collection envelope's shape is fixed).
	PaginationKey string
	// RPC is the fully-qualified method name (e.g.
	// "library.v1.BookService.GetBook").
	RPC string
	// BodyField is the binding's google.api.http `body`: the request field the HTTP
	// body maps to ("document"), "*" when the body is the whole request, "" when the
	// binding has no body. It tells the error edge which prefix of a field violation's
	// path the REST caller never wrote.
	BodyField string
	// RequestEnvelope reports whether the operation's request body should be
	// wrapped in the JSON:API {data: {type, attributes}} shape — true only for
	// the CREATE and UPDATE roles.
	RequestEnvelope bool
}

// httpBinding is one google.api.http binding extracted from a method: a verb and
// its path template. A method with additional_bindings yields more than one.
type httpBinding struct {
	// verb is the HTTP method (GET/POST/PUT/PATCH/DELETE).
	verb string
	// path is the google.api.http path template for this binding.
	path string
	// body is the rule's google.api.http body field ("" when it has none).
	body string
}

// jsonAPIExtensions holds the jsonapi.v1 extensions resolved from a descriptor
// set's own definitions, shared by the route table and the completeness gate so
// the two read the identical surface.
type jsonAPIExtensions struct {
	// svc is the (jsonapi.v1.service) file option.
	svc protoreflect.ExtensionType

	// res is the (jsonapi.v1.resource) message option.
	res protoreflect.ExtensionType

	// op is the (jsonapi.v1.operation) method option.
	op protoreflect.ExtensionType

	// types resolves extension values during option decoding.
	types *protoregistry.Types
}

// resolveJSONAPIExtensions finds the three jsonapi.v1 extensions, failing loudly
// when the descriptor set does not define them.
func resolveJSONAPIExtensions(types *protoregistry.Types) (*jsonAPIExtensions, error) {
	svcExt, _ := types.FindExtensionByName(ServiceExtension)
	resExt, _ := types.FindExtensionByName(ResourceExtension)
	opExt, _ := types.FindExtensionByName(OperationExtension)

	if svcExt == nil || resExt == nil || opExt == nil {
		return nil, apperr.New(
			apperr.CodeInvalidInput,
			fmt.Sprintf(
				"descriptor set is missing the %s / %s / %s extension definitions",
				ServiceExtension,
				ResourceExtension,
				OperationExtension,
			),
		)
	}

	return &jsonAPIExtensions{svc: svcExt, res: resExt, op: opExt, types: types}, nil
}

// surfaceVisitor receives each method of the JSON:API REST surface.
type surfaceVisitor func(svc Service, md protoreflect.MethodDescriptor) error

// walkSurface visits every method of every (jsonapi.v1.service) file, stopping at
// the first error.
func (x *jsonAPIExtensions) walkSurface(
	files *protoregistry.Files,
	visit surfaceVisitor,
) error {
	var walkErr error

	files.RangeFiles(func(fd protoreflect.FileDescriptor) bool {
		walkErr = x.visitFile(fd, visit)

		return walkErr == nil
	})

	return walkErr
}

// visitFile visits each service of fd, skipping a file outside the REST surface.
func (x *jsonAPIExtensions) visitFile(
	fileDescriptor protoreflect.FileDescriptor,
	visit surfaceVisitor,
) error {
	svc, ok, err := ReadService(fileDescriptor, x.svc, x.types)
	if err != nil {
		return apperr.Wrap(err, apperr.CodeInternal, fileDescriptor.Path())
	}

	if !ok {
		return nil // not part of the JSON:API REST surface
	}

	services := fileDescriptor.Services()
	for i := range services.Len() {
		err := visitServiceMethods(services.Get(i), svc, visit)
		if err != nil {
			return err
		}
	}

	return nil
}

// visitServiceMethods visits each method of one service, stopping at the first error.
func visitServiceMethods(
	sd protoreflect.ServiceDescriptor, svc Service, visit surfaceVisitor,
) error {
	methods := sd.Methods()
	for i := range methods.Len() {
		err := visit(svc, methods.Get(i))
		if err != nil {
			return err
		}
	}

	return nil
}

// methodRoutes is one method's decoded annotations and HTTP bindings; a gRPC-only
// method has no bindings.
type methodRoutes struct {
	// rpc is the method's full name.
	rpc string

	// resource is the decoded (jsonapi.v1.resource) of the response.
	resource Resource

	// bindings is every google.api.http binding on the method.
	bindings []httpBinding

	// action reports the (jsonapi.v1.operation){action} marker.
	action bool
}

// binding builds the Classify input for one of the method's HTTP bindings.
func (m *methodRoutes) binding(b httpBinding) Binding {
	return Binding{
		RPC:           m.rpc,
		HTTPMethod:    b.verb,
		PathTemplate:  b.path,
		SingleKey:     m.resource.SingleKey,
		CollectionKey: m.resource.CollectionKey,
		Action:        m.action,
	}
}

// entry builds the RouteEntry of one classified HTTP binding.
func (m *methodRoutes) entry(binding httpBinding, role Role) RouteEntry {
	return RouteEntry{
		Method:          strings.ToUpper(binding.verb),
		PathTemplate:    binding.path,
		Role:            role,
		ResourceType:    m.resource.Type,
		SingleKey:       m.resource.SingleKey,
		CollectionKey:   m.resource.CollectionKey,
		PaginationKey:   m.resource.PaginationKey,
		BodyField:       binding.body,
		RequestEnvelope: role == RoleCreate || role == RoleUpdate,
		RPC:             m.rpc,
	}
}

// methodRoutes decodes md's annotations. A malformed annotation or a type-less
// resource is an error; a gRPC-only method returns no bindings and no error.
func (x *jsonAPIExtensions) methodRoutes(
	methodDescriptor protoreflect.MethodDescriptor,
) (*methodRoutes, error) {
	bindings, err := methodHTTPBindings(methodDescriptor)
	if err != nil {
		return nil, err
	}

	routes := &methodRoutes{
		rpc:      string(methodDescriptor.FullName()),
		bindings: bindings,
		resource: stdx.Zero[Resource](),
		action:   false,
	}
	if len(bindings) == 0 {
		return routes, nil // gRPC-only method — not a REST route
	}

	routes.action, err = readOperation(methodDescriptor, x.op, x.types)
	if err != nil {
		return nil, apperr.Wrap(err, apperr.CodeInternal, routes.rpc)
	}

	secondResourceConfig, hasRes, err := ReadResource(
		methodDescriptor.Output(),
		x.res,
		x.types,
	)
	if err != nil {
		return nil, apperr.Wrap(err, apperr.CodeInternal, routes.rpc)
	}

	if hasRes && secondResourceConfig.Type == "" {
		return nil, apperr.New(
			apperr.CodeInvalidInput,
			fmt.Sprintf(
				"%s: response %q: (jsonapi.v1.resource) is missing required field 'type'",
				routes.rpc, methodDescriptor.Output().Name(),
			),
		)
	}

	routes.resource = secondResourceConfig

	return routes, nil
}

// skipPolicy reports whether an unclassifiable binding of rpc is skipped rather than
// failing the walk.
type skipPolicy func(rpc string) bool

// exemptPolicy skips an unclassifiable binding only when its RPC is in exempt: the
// generator's policy, under which a built table never lacks a non-exempt RPC.
func exemptPolicy(exempt map[string]bool) skipPolicy {
	return func(rpc string) bool { return exempt[rpc] }
}

// routeEntriesForMethod classifies one method's HTTP bindings into RouteEntries.
// It returns nil (no entries, no error) for a gRPC-only method. An unclassifiable
// binding whose RPC skip accepts is skipped; otherwise Classify's coded error is
// propagated. A classifiable binding always gets its entry, whatever skip says.
func routeEntriesForMethod(
	md protoreflect.MethodDescriptor,
	exts *jsonAPIExtensions,
	skip skipPolicy,
) ([]RouteEntry, error) {
	routes, err := exts.methodRoutes(md)
	if err != nil {
		return nil, err
	}

	var out []RouteEntry

	for _, secondHTTPBinding := range routes.bindings {
		role, err := Classify(new(routes.binding(secondHTTPBinding)))
		if err != nil && skip(routes.rpc) {
			continue // a genuine action/internal RPC — skipped, not fatal
		}

		if err != nil {
			return nil, err
		}

		out = append(out, routes.entry(secondHTTPBinding, role))
	}

	return out, nil
}

// methodHTTPBindings extracts every google.api.http binding on a method (the
// primary pattern plus each additional_binding), so a method with more than one
// route can't be silently envelope-less. A method with no http option is
// gRPC-only and yields no bindings. A `custom` (AIP colon-method) binding is an
// error rather than a silent mis-verbing — the repo has none today, and this
// keeps a future one from slipping through unclassified.
func methodHTTPBindings(
	methodDescriptor protoreflect.MethodDescriptor,
) ([]httpBinding, error) {
	opts := methodDescriptor.Options()
	if opts == nil || !proto.HasExtension(opts, annotations.E_Http) {
		return nil, nil
	}

	rule, ok := proto.GetExtension(opts, annotations.E_Http).(*annotations.HttpRule)
	if !ok || rule == nil {
		return nil, nil
	}

	rpc := string(methodDescriptor.FullName())

	rules := append([]*annotations.HttpRule{rule}, rule.GetAdditionalBindings()...)
	out := make([]httpBinding, 0, len(rules))

	for _, r := range rules {
		b, err := bindingFromRule(rpc, r)
		if err != nil {
			return nil, err
		}

		out = append(out, b)
	}

	return out, nil
}

// bindingFromRule maps a single HttpRule's verb, path and body to an httpBinding,
// erroring on a `custom` binding or a pattern-less rule.
func bindingFromRule(rpc string, rule *annotations.HttpRule) (httpBinding, error) {
	binding, err := verbBinding(rpc, rule)
	if err != nil {
		return httpBinding{}, err
	}

	binding.body = rule.GetBody()

	return binding, nil
}

// verbBinding maps a rule's verb+path oneof to an httpBinding without its body.
func verbBinding(rpc string, rule *annotations.HttpRule) (httpBinding, error) {
	switch httpPattern := rule.GetPattern().(type) {
	case *annotations.HttpRule_Get:
		return httpBinding{verb: "GET", path: httpPattern.Get, body: ""}, nil
	case *annotations.HttpRule_Put:
		return httpBinding{verb: "PUT", path: httpPattern.Put, body: ""}, nil
	case *annotations.HttpRule_Post:
		return httpBinding{verb: "POST", path: httpPattern.Post, body: ""}, nil
	case *annotations.HttpRule_Patch:
		return httpBinding{verb: "PATCH", path: httpPattern.Patch, body: ""}, nil
	case *annotations.HttpRule_Delete:
		return httpBinding{verb: "DELETE", path: httpPattern.Delete, body: ""}, nil
	case *annotations.HttpRule_Custom:
		return httpBinding{}, apperr.InvalidInput(fmt.Sprintf(
			"RPC %q uses a custom (colon-method) http binding, which the route table does not "+
				"support",
			rpc,
		))
	default:
		return httpBinding{}, apperr.InvalidInput(fmt.Sprintf(
			"RPC %q has a google.api.http rule with no verb pattern", rpc,
		))
	}
}

// sortRouteEntries orders entries by (PathTemplate, Method) in place, so the
// emitted route table is deterministic regardless of file/method walk order.
func sortRouteEntries(entries []RouteEntry) {
	slices.SortFunc(entries, func(currentRouteEntry, routeEntry RouteEntry) int {
		// RPC tiebreaker: total order so the emitted table is deterministic even
		// if two RPCs bind the same (path, method).
		return cmp.Or(
			cmp.Compare(currentRouteEntry.PathTemplate, routeEntry.PathTemplate),
			cmp.Compare(currentRouteEntry.Method, routeEntry.Method),
			cmp.Compare(currentRouteEntry.RPC, routeEntry.RPC),
		)
	})
}
