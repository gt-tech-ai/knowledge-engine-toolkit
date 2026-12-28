// Package routes reads the JSON:API REST surface of a set of proto descriptors: the
// jsonapi.v1 annotations, each method's google.api.http bindings, and the Role that
// Classify gives each binding. It is the one walk that the route-table generator and its
// completeness gate (foundation/openapi) and the boot-time route check
// (transport/jsonapi.CheckRoutes) share, so the three can never disagree.
//
// Build emits the route table of a marshaled descriptor set; CheckCompleteness lists
// the RPCs it cannot classify; Of derives the same rows from a binary's linked
// service descriptors. The package links only the protobuf runtime, never the OpenAPI
// converter or go/format, so a server that checks its routes carries no generator.
package routes
