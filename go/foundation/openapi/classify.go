package openapi

import "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/openapi/routes"

// Role is the JSON:API operation role a REST RPC is classified into; see routes.Role.
// The classifier lives in foundation/openapi/routes so a server can check its route
// table without linking this generator.
type Role = routes.Role

// The JSON:API operation roles; see the routes package.
const (
	// RoleList is a collection read.
	RoleList = routes.RoleList
	// RoleGetOne is a single-resource read.
	RoleGetOne = routes.RoleGetOne
	// RoleCreate is a resource creation.
	RoleCreate = routes.RoleCreate
	// RoleUpdate is a resource replacement or patch.
	RoleUpdate = routes.RoleUpdate
	// RoleDelete is a resource deletion.
	RoleDelete = routes.RoleDelete
	// RoleAction is a non-CRUD operation.
	RoleAction = routes.RoleAction
)

// Binding is the descriptor-free input Classify operates over; see routes.Binding.
type Binding = routes.Binding

// Classify derives the JSON:API Role of a REST RPC from its Binding, or returns a
// coded error naming the RPC when it is unclassifiable; see routes.Classify. b must
// not be nil.
func Classify(b *Binding) (Role, error) {
	return routes.Classify(b)
}
