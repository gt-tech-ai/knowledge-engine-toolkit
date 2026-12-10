package unit_test

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/protobuf/types/descriptorpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/fsys"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/openapi"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
)

// listSwagger is the swagger a list RPC's generator emits for a response carrying the
// documents collection, its pagination and one member beside them (callerClearance).
const listSwagger = `{"swagger":"2.0","info":{"title":"t"},
  "paths":{"/api/v1/documents":{"get":{"operationId":"ListDocuments",
    "responses":{"200":{"description":"ok",
      "schema":{"$ref":"#/definitions/DocumentList"}}}}}},
  "definitions":{
    "Document":{"type":"object","properties":{"id":{"type":"string"},
      "name":{"type":"string"}}},
    "PaginationResponse":{"type":"object","properties":{
      "totalCount":{"type":"integer","format":"int32"}}},
    "DocumentList":{"type":"object","properties":{
      "documents":{"type":"array","items":{"$ref":"#/definitions/Document"}},
      "pagination":{"$ref":"#/definitions/PaginationResponse"},
      "callerClearance":{"type":"string"}}}}}`

// TestOpenAPI_CollectionMetaCarriesTheResponsesOtherMembers tests the list envelope's
// meta schema.
//
// Why this test is important:
//   - the JSON:API middleware copies every list-response member other than the
//     collection and the pagination into the document's meta; a spec that documents
//     only totalCount gives a generated client no type for those members, so a
//     caller reads them untyped or not at all.
//
// What it tests:
//   - a list response with a member beside its collection and pagination yields a
//     meta schema holding totalCount and that member, and neither the collection nor
//     the pagination.
func TestOpenAPI_CollectionMetaCarriesTheResponsesOtherMembers(t *testing.T) {
	t.Parallel()

	jsonapiSetter := fixtures.NewJSONAPISetter(t, fixtures.JSONAPIAnnotations(t))
	messages := []*descriptorpb.DescriptorProto{
		fixtures.PagedResourceMessage(
			&jsonapiSetter, textDocumentlist, textDocuments, textDocuments, "pagination",
		),
		fixtures.EmptyMessage(textEmptyTitle),
	}
	methods := []*descriptorpb.MethodDescriptorProto{
		fixtures.Method("ListDocuments", textEmptyTitle, textDocumentlist,
			jsonapiSetter.MethodOpts(textGetUpper, textAPIV1Documents)),
	}
	descPath, routes, inDir := openAPIFixtureDirs(
		t,
		fixtures.BuildRouteFDS(t, jsonapiSetter.FileOptsWithService(), messages, methods),
	)
	require.NoError(t, os.WriteFile(
		filepath.Join(inDir, textTest, textV1, textTestSwaggerJSON),
		[]byte(listSwagger), writeFileInput,
	))

	res, err := openapi.Convert(fsys.NewOSFS(), inDir,
		filepath.Join(t.TempDir(), textOut), descPath, routes, nil)
	require.NoError(t, err)

	data, err := os.ReadFile(res.Written[0])
	require.NoError(t, err)

	var spec map[string]any

	require.NoError(t, json.Unmarshal(data, &spec))

	metaProps := collectionMetaProperties(t, spec)
	assert.Contains(t, metaProps, textTotalCount)
	assert.Contains(t, metaProps, "callerClearance")
	assert.NotContains(t, metaProps, textDocuments)
	assert.NotContains(t, metaProps, "pagination")
}

// collectionMetaProperties returns the properties of the list envelope's meta schema
// in spec, following a $ref to a component.
func collectionMetaProperties(t *testing.T, spec map[string]any) map[string]any {
	t.Helper()

	schemas := openapiAsMap(t,
		openapiAsMap(t, spec["components"], "components")["schemas"], "schemas")
	resolve := func(schema map[string]any) map[string]any {
		ref, ok := schema[textRef].(string)
		if !ok {
			return schema
		}

		name := strings.TrimPrefix(ref, "#/components/schemas/")

		return openapiAsMap(t, schemas[name], name)
	}

	env := resolve(successSchema(t, spec, textAPIV1Documents, "get"))
	meta := resolve(openapiAsMap(t,
		openapiAsMap(t, env["properties"], textProps)[textMeta], textMeta))

	return openapiAsMap(t, meta["properties"], textProps)
}
