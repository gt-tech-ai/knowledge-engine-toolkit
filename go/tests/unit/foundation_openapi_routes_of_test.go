package unit_test

// Black-box tests for routes.Of, which derives the route rows the generator
// would emit from linked service descriptors. They compare it with
// openapi.BuildRouteTable over the same synthetic descriptor set (tests/fixtures), with
// the options decoded both as unknown bytes and as known extension fields.

import (
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/genproto/googleapis/api/annotations"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/reflect/protoregistry"
	"google.golang.org/protobuf/types/descriptorpb"
	"google.golang.org/protobuf/types/dynamicpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	codec "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/jsonapi"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/openapi"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/openapi/routes"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/transport/jsonapi"
)

// routesOfMethods is the documents surface plus one method of each kind the generator
// skips: an unclassifiable GET, an unmarked POST action and a gRPC-only method.
func routesOfMethods(
	setter *fixtures.JSONAPISetter,
) []*descriptorpb.MethodDescriptorProto {
	return append(docMethods(setter),
		fixtures.Method("RawExport", textEmptyTitle, textEmptyTitle,
			setter.MethodOpts(textGetUpper, checkExportPath)),
		fixtures.Method("Reindex", textEmptyTitle, textDocumentTitle,
			setter.MethodOpts(textPost, checkReindexPath)),
		fixtures.Method("Ping", textEmptyTitle, textEmptyTitle, nil),
	)
}

// routesOfLinkedResolver resolves the synthetic jsonapi extensions, as the registry of a
// binary that links the generated annotation stubs does.
func routesOfLinkedResolver(t *testing.T) *protoregistry.Types {
	t.Helper()

	types := new(protoregistry.Types)
	exts := fixtures.JSONAPIAnnotations(t).Extensions()

	for i := range exts.Len() {
		require.NoError(
			t,
			types.RegisterExtension(dynamicpb.NewExtensionType(exts.Get(i))),
		)
	}

	return types
}

// TestRoutesOf_AgreesWithTheGenerator tests that routes.Of returns exactly the rows
// BuildRouteTable emits for the same service.
//
// Why this test is important:
//   - The boot check is only as right as this agreement: a row routes.Of invents refuses
//     a fresh table, and a row it drops lets a stale one through.
//
// What it tests:
//   - with the jsonapi options decoded as unknown bytes and as known extension fields,
//     routes.Of equals the generator's table, which exempts every unclassifiable RPC
//     (the unclassifiable GET and the unmarked POST action), and both skip the gRPC-only
//     method;
//   - a classifiable RPC listed as exempt still gets its row from the generator, so the
//     two agree there too.
func TestRoutesOf_AgreesWithTheGenerator(t *testing.T) {
	t.Parallel()

	setter := checkDocSetter(t)
	fds := fixtures.BuildRouteFDS(t, setter.FileOptsWithService(), docMessages(&setter),
		routesOfMethods(&setter))
	want := checkGeneratorRows(t, fds)

	for name, resolver := range map[string]protoregistry.ExtensionTypeResolver{
		"unknown option bytes": nil,
		"linked option fields": routesOfLinkedResolver(t),
	} {
		got, err := routes.Of(checkServiceOf(t, fds, resolver))
		require.NoError(t, err, name)
		assert.Equal(t, want, got, name)
	}

	exempt := map[string]bool{
		checkGetDocument:                true,
		checkServiceName + ".RawExport": true,
		checkServiceName + ".Reindex":   true,
	}
	table, err := openapi.BuildRouteTable(fds, exempt)
	require.NoError(t, err)
	assert.Equal(t, want, table[checkTableName])
}

// TestRoutesOf_NoServicesHasNoRows tests that routes.Of of nothing is nothing.
//
// Why this test is important:
//   - A composition root that serves no JSON:API service must pass the check.
//
// What it tests:
//   - routes.Of with no services returns no rows and no error.
func TestRoutesOf_NoServicesHasNoRows(t *testing.T) {
	t.Parallel()

	got, err := routes.Of()
	require.NoError(t, err)
	assert.Empty(t, got)
}

// TestRoutesOf_RefusesACustomBinding tests that a binding the generator rejects is an
// error from routes.Of, and that CheckRoutes refuses on it.
//
// Why this test is important:
//   - A descriptor the generator cannot read must stop the server, never yield a
//     partial table the check then accepts.
//
// What it tests:
//   - a method with a custom (colon-method) google.api.http binding makes RoutesOf
//     return a CodeInternal error naming the RPC;
//   - CheckRoutes returns a CodeInternal error for the same service.
func TestRoutesOf_RefusesACustomBinding(t *testing.T) {
	t.Parallel()

	setter := checkDocSetter(t)
	opts := new(descriptorpb.MethodOptions)
	proto.SetExtension(opts, annotations.E_Http, &annotations.HttpRule{
		Selector: "", Body: "", ResponseBody: "", AdditionalBindings: nil,
		Pattern: &annotations.HttpRule_Custom{Custom: &annotations.CustomHttpPattern{
			Kind: "HEAD", Path: textAPIV1Documents,
		}},
	})

	methods := append(docMethods(&setter),
		fixtures.Method("Head", textEmptyTitle, textEmptyTitle, opts))
	fds := fixtures.BuildRouteFDS(t, setter.FileOptsWithService(), docMessages(&setter),
		methods)
	svc := checkServiceOf(t, fds, nil)

	_, err := routes.Of(svc)
	require.Error(t, err)
	assert.Equal(t, apperr.CodeInternal, apperr.Code(err))
	assert.Contains(t, err.Error(), checkServiceName+".Head")

	err = jsonapi.CheckRoutes(codec.Config{BasePath: "", Routes: nil}, svc)
	require.Error(t, err)
	assert.Equal(t, apperr.CodeInternal, apperr.Code(err))
}
