package unit_test

// Black-box tests for jsonapi.CheckRoutes, the boot-time check that a server's JSON:API
// route table agrees with the service descriptors it serves. They build the documents
// surface with the synthetic descriptor builders in tests/fixtures (the same input the
// route-table generator tests use), take the generator's own table as the "fresh" table,
// and then remove, alter or add rows to pin every refusal.

import (
	"slices"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/reflect/protodesc"
	"google.golang.org/protobuf/reflect/protoreflect"
	"google.golang.org/protobuf/reflect/protoregistry"
	"google.golang.org/protobuf/types/descriptorpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	codec "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/jsonapi"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/openapi"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/transport/jsonapi"
)

const (
	// checkServiceName is the full name of the fixture's service.
	checkServiceName = "test.v1.TestService"
	// checkTableName is the (jsonapi.v1.service) name the generator keys its table by.
	checkTableName = "testsvc"
	// checkGetDocument is the full name of the fixture's GetDocument RPC.
	checkGetDocument = checkServiceName + ".GetDocument"
	// checkListDocuments is the full name of the fixture's ListDocuments RPC.
	checkListDocuments = checkServiceName + ".ListDocuments"
	// checkUpdateDocument is the full name of the fixture's UpdateDocument RPC.
	checkUpdateDocument = checkServiceName + ".UpdateDocument"
	// checkExportPath is a GET path whose response carries no resource.
	checkExportPath = "/api/v1/documents/export"
	// checkReindexPath is an instance path: a POST there returning a resource, with no
	// action marker, is ambiguous. (A ":verb" suffix would classify as CREATE, since the
	// path no longer ends in a parameter.)
	checkReindexPath = textAPIV1DocumentsDocument
	// checkPut is the PUT verb.
	checkPut = "PUT"
	// checkMissing prefixes a missing-row problem.
	checkMissing = "missing "
	// checkBinding is the length of an additional binding (verb, path).
	checkBinding = 2
)

// checkDocSetter returns the jsonapi option setter for the synthetic annotations file.
func checkDocSetter(t *testing.T) fixtures.JSONAPISetter {
	t.Helper()

	return fixtures.NewJSONAPISetter(t, fixtures.JSONAPIAnnotations(t))
}

// checkSurface builds the descriptor set of one test.v1.TestService file and returns
// the service, loaded as a server links it, and the table the generator emits for it.
func checkSurface(
	t *testing.T,
	fileOpts *descriptorpb.FileOptions,
	messages []*descriptorpb.DescriptorProto,
	methods []*descriptorpb.MethodDescriptorProto,
) (protoreflect.ServiceDescriptor, codec.Config) {
	t.Helper()

	fds := fixtures.BuildRouteFDS(t, fileOpts, messages, methods)

	return checkServiceOf(t, fds, nil), checkFreshConfig(t, fds)
}

// checkDocSurface is checkSurface over the documents surface.
func checkDocSurface(t *testing.T) (protoreflect.ServiceDescriptor, codec.Config) {
	t.Helper()

	setter := checkDocSetter(t)

	return checkSurface(t, setter.FileOptsWithService(), docMessages(&setter),
		docMethods(&setter))
}

// checkServiceOf loads fds and returns test.v1.TestService. A non-nil resolver decodes
// the options' jsonapi extensions as known fields, as linked generated stubs do; nil
// leaves them unknown bytes.
func checkServiceOf(
	t *testing.T,
	fds []byte,
	resolver protoregistry.ExtensionTypeResolver,
) protoreflect.ServiceDescriptor {
	t.Helper()

	var set descriptorpb.FileDescriptorSet

	var unmarshal proto.UnmarshalOptions

	unmarshal.Resolver = resolver
	require.NoError(t, unmarshal.Unmarshal(fds, &set))

	files, err := protodesc.NewFiles(&set)
	require.NoError(t, err)

	desc, err := files.FindDescriptorByName(checkServiceName)
	require.NoError(t, err)

	svc, ok := desc.(protoreflect.ServiceDescriptor)
	require.True(t, ok, "test.v1.TestService is a service")

	return svc
}

// checkGeneratorRows is the generator's table for fds, every unclassifiable RPC exempt
// (the exempt set a real surface keeps in its config).
func checkGeneratorRows(t *testing.T, fds []byte) []openapi.RouteEntry {
	t.Helper()

	violations, err := openapi.CheckCompleteness(fds, nil)
	require.NoError(t, err)

	exempt := map[string]bool{}
	for _, violation := range violations {
		exempt[violation.RPC] = true
	}

	table, err := openapi.BuildRouteTable(fds, exempt)
	require.NoError(t, err)

	return table[checkTableName]
}

// checkFreshConfig converts the generator's table for fds into the runtime config, field
// by field, as the generated routes.go does.
func checkFreshConfig(t *testing.T, fds []byte) codec.Config {
	t.Helper()

	rows := checkGeneratorRows(t, fds)
	routes := make([]codec.RouteEntry, 0, len(rows))

	for i := range rows {
		row := &rows[i]

		routes = append(routes, codec.RouteEntry{
			Method:          row.Method,
			PathTemplate:    row.PathTemplate,
			Role:            codec.Role(row.Role),
			ResourceType:    row.ResourceType,
			SingleKey:       row.SingleKey,
			CollectionKey:   row.CollectionKey,
			PaginationKey:   row.PaginationKey,
			RPC:             row.RPC,
			BodyField:       row.BodyField,
			RequestEnvelope: row.RequestEnvelope,
		})
	}

	return codec.Config{BasePath: textAPIV1Documents, Routes: routes}
}

// checkWithout returns cfg without the rows of the named RPCs.
func checkWithout(cfg codec.Config, rpcs ...string) codec.Config {
	cfg.Routes = slices.DeleteFunc(
		slices.Clone(cfg.Routes),
		func(row codec.RouteEntry) bool {
			return slices.Contains(rpcs, row.RPC)
		},
	)

	return cfg
}

// TestCheckRoutes_FreshTablePasses tests that the generator's own table agrees with the
// descriptors it was generated from.
//
// Why this test is important:
//   - A check that refuses a fresh table would stop every server from starting.
//
// What it tests:
//   - CheckRoutes returns nil for the documents surface and its generated table, and
//     for no services at all.
func TestCheckRoutes_FreshTablePasses(t *testing.T) {
	t.Parallel()

	svc, cfg := checkDocSurface(t)

	require.NoError(t, jsonapi.CheckRoutes(cfg, svc))
	require.NoError(t, jsonapi.CheckRoutes(cfg))
}

// TestCheckRoutes_NamesAMissingRow tests that a table without the row of a classified
// binding is refused, naming the RPC, method and path.
//
// Why this test is important:
//   - A server built with a table older than its descriptors answers the new route with
//     the raw proto JSON: the middleware passes an unmatched path through.
//
// What it tests:
//   - the error is CodeInternal and its message names the missing GetDocument GET row;
//   - two missing rows are both named, in sorted order, with the count.
func TestCheckRoutes_NamesAMissingRow(t *testing.T) {
	t.Parallel()

	svc, cfg := checkDocSurface(t)

	err := jsonapi.CheckRoutes(checkWithout(cfg, checkGetDocument), svc)
	require.Error(t, err)
	assert.Equal(t, apperr.CodeInternal, apperr.Code(err))
	assert.Contains(t, err.Error(),
		checkMissing+checkGetDocument+" "+textGetUpper+" "+textAPIV1DocumentsDocument)

	err = jsonapi.CheckRoutes(
		checkWithout(cfg, checkGetDocument, checkListDocuments),
		svc,
	)
	require.Error(t, err)

	msg := err.Error()
	assert.Contains(t, msg, "(2)")
	assert.Contains(t, msg, checkMissing+checkListDocuments+" "+textGetUpper)
	assert.Less(
		t,
		strings.Index(msg, checkGetDocument),
		strings.Index(msg, checkListDocuments),
		"the problems are sorted",
	)
}

// TestCheckRoutes_NamesAStaleRow tests that a row whose resource keys differ from the
// descriptors is refused, naming the first differing field and both values.
//
// Why this test is important:
//   - A stale key envelopes the wrong response member, which is as wrong as no envelope.
//
// What it tests:
//   - a GetDocument row with SingleKey "doc" (the descriptor says "document") is named
//     stale, with the field and both values.
func TestCheckRoutes_NamesAStaleRow(t *testing.T) {
	t.Parallel()

	svc, cfg := checkDocSurface(t)

	cfg.Routes = slices.Clone(cfg.Routes)

	for i := range cfg.Routes {
		if cfg.Routes[i].RPC == checkGetDocument {
			cfg.Routes[i].SingleKey = "doc"
		}
	}

	err := jsonapi.CheckRoutes(cfg, svc)
	require.Error(t, err)

	msg := err.Error()
	assert.Contains(
		t,
		msg,
		"stale "+checkGetDocument+" "+textGetUpper+" "+textAPIV1DocumentsDocument+": SingleKey",
	)
	assert.Contains(t, msg, `"doc"`)
	assert.Contains(t, msg, `"document"`)
}

// TestCheckRoutes_MethodsTheGeneratorSkipsNeedNoRow tests that a binding the generator
// never emits needs no row: an unclassifiable one, an unmarked POST action and a
// gRPC-only method.
//
// Why this test is important:
//   - The check must ask for exactly the generator's rows; asking for more would refuse a
//     fresh table that exempts a raw-response or internal RPC.
//
// What it tests:
//   - a GET whose response has no resource, a POST on an instance with no action
//     marker and a method without google.api.http each leave CheckRoutes nil, and the
//     fresh table has no row for them.
func TestCheckRoutes_MethodsTheGeneratorSkipsNeedNoRow(t *testing.T) {
	t.Parallel()

	setter := checkDocSetter(t)
	cases := map[string]*descriptorpb.MethodDescriptorProto{
		"unclassifiable GET": fixtures.Method("RawExport", textEmptyTitle, textEmptyTitle,
			setter.MethodOpts(textGetUpper, checkExportPath)),
		"unmarked POST action": fixtures.Method(
			"Reindex",
			textEmptyTitle,
			textDocumentTitle,
			setter.MethodOpts(textPost, checkReindexPath),
		),
		"gRPC-only": fixtures.Method("Ping", textEmptyTitle, textEmptyTitle, nil),
	}

	for name, method := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			methods := append(docMethods(&setter), method)
			svc, cfg := checkSurface(
				t,
				setter.FileOptsWithService(),
				docMessages(&setter),
				methods,
			)

			require.NoError(t, jsonapi.CheckRoutes(cfg, svc))

			rpc := checkServiceName + "." + method.GetName()
			assert.False(
				t,
				slices.ContainsFunc(cfg.Routes, func(row codec.RouteEntry) bool {
					return row.RPC == rpc
				}),
				"the generator emits no row for %s",
				rpc,
			)
		})
	}
}

// TestCheckRoutes_FileOutsideTheSurfaceNeedsNoRow tests that a service whose file carries
// no (jsonapi.v1.service) option needs no row.
//
// Why this test is important:
//   - A server also serves plain gRPC services; the check must not ask them for rows.
//
// What it tests:
//   - the documents methods in a file without the service option, with an empty table,
//     leave CheckRoutes nil.
func TestCheckRoutes_FileOutsideTheSurfaceNeedsNoRow(t *testing.T) {
	t.Parallel()

	setter := checkDocSetter(t)
	svc, cfg := checkSurface(t, nil, docMessages(&setter), docMethods(&setter))

	assert.Empty(t, cfg.Routes)
	require.NoError(t, jsonapi.CheckRoutes(cfg, svc))
}

// TestCheckRoutes_JudgesExtraRowsOnlyForServedServices tests that a row naming a method
// of a checked service that the generator would not emit is refused, and a row of another
// service is not judged.
//
// Why this test is important:
//   - A row left behind by a removed RPC is stale config; a row of a service this check
//     was not given belongs to another check.
//
// What it tests:
//   - a row for test.v1.TestService.Gone is named extra;
//   - a row for other.v1.OtherService.List leaves CheckRoutes nil.
func TestCheckRoutes_JudgesExtraRowsOnlyForServedServices(t *testing.T) {
	t.Parallel()

	svc, cfg := checkDocSurface(t)
	gone := checkServiceName + ".Gone"
	extra := func(rpc string) codec.Config {
		withRow := cfg

		withRow.Routes = append(slices.Clone(cfg.Routes), codec.RouteEntry{
			Method: textGetUpper, PathTemplate: "/api/v1/gone", Role: codec.RoleList,
			ResourceType: "", SingleKey: "", CollectionKey: "", PaginationKey: "",
			RPC: rpc, BodyField: "", RequestEnvelope: false,
		})

		return withRow
	}

	err := jsonapi.CheckRoutes(extra(gone), svc)
	require.Error(t, err)
	assert.Contains(t, err.Error(), "extra "+gone)

	require.NoError(t, jsonapi.CheckRoutes(extra("other.v1.OtherService.List"), svc))
}

// TestCheckRoutes_ChecksEveryBindingOfAMethod tests that each google.api.http binding of
// a method needs its own row.
//
// Why this test is important:
//   - An additional binding is a second route; a table holding only the primary one
//     passes the second through unenveloped.
//
// What it tests:
//   - UpdateDocument with an additional PUT binding, and a table without the PUT row, is
//     refused naming PUT and the path.
func TestCheckRoutes_ChecksEveryBindingOfAMethod(t *testing.T) {
	t.Parallel()

	setter := checkDocSetter(t)
	methods := docMethods(&setter)

	for _, method := range methods {
		if method.GetName() == "UpdateDocument" {
			method.Options = setter.MethodOpts(textPatch, textAPIV1DocumentsDocument,
				[checkBinding]string{checkPut, textAPIV1DocumentsDocument})
		}
	}

	svc, cfg := checkSurface(
		t,
		setter.FileOptsWithService(),
		docMessages(&setter),
		methods,
	)

	cfg.Routes = slices.DeleteFunc(
		slices.Clone(cfg.Routes),
		func(row codec.RouteEntry) bool {
			return row.RPC == checkUpdateDocument && row.Method == checkPut
		},
	)

	err := jsonapi.CheckRoutes(cfg, svc)
	require.Error(t, err)
	assert.Contains(t, err.Error(),
		checkMissing+checkUpdateDocument+" "+checkPut+" "+textAPIV1DocumentsDocument)
}

// TestCheckRoutes_RefusesADuplicateOrCollidingRow tests that a repeated row, and another
// service's row on a wanted method and path, are refused.
//
// Why this test is important:
//   - The middleware matches a request by method and path, so two rows for one route
//     leave which one envelopes the response to table order; a row of a service the
//     check was not given must still not take a route the checked service owns.
//
// What it tests:
//   - the GetDocument row listed twice is named duplicate;
//   - an other.v1.OtherService.Get row with method "get" on the GetDocument path is
//     named colliding, upper-cased, though its service is not judged otherwise.
func TestCheckRoutes_RefusesADuplicateOrCollidingRow(t *testing.T) {
	t.Parallel()

	svc, cfg := checkDocSurface(t)
	getRow := slices.IndexFunc(cfg.Routes, func(row codec.RouteEntry) bool {
		return row.RPC == checkGetDocument
	})
	require.GreaterOrEqual(t, getRow, 0, "the fresh table has a GetDocument row")

	twice := cfg

	twice.Routes = append(slices.Clone(cfg.Routes), cfg.Routes[getRow])

	err := jsonapi.CheckRoutes(twice, svc)
	require.Error(t, err)
	assert.Contains(t, err.Error(),
		"duplicate "+checkGetDocument+" "+textGetUpper+" "+textAPIV1DocumentsDocument)

	other := cfg.Routes[getRow]

	other.RPC, other.Method = "other.v1.OtherService.Get", "get"

	colliding := cfg

	colliding.Routes = append(slices.Clone(cfg.Routes), other)

	err = jsonapi.CheckRoutes(colliding, svc)
	require.Error(t, err)
	assert.Contains(
		t,
		err.Error(),
		"colliding other.v1.OtherService.Get "+textGetUpper+" "+textAPIV1DocumentsDocument,
	)
}
