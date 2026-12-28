package openapi

import "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/openapi/routes"

// Violation is one REST RPC the completeness gate rejects; see routes.Violation.
type Violation = routes.Violation

// CheckCompleteness returns every REST RPC of a marshaled FileDescriptorSet that cannot
// be classified into a JSON:API role and is not exempt, sorted by RPC: the collect-all
// sibling of BuildRouteTable over the identical surface. A reader error (unparseable
// descriptor, malformed annotation, custom binding) is the error result. See
// routes.CheckCompleteness.
func CheckCompleteness(
	fdsBytes []byte,
	exempt map[string]bool,
) ([]Violation, error) {
	return routes.CheckCompleteness(fdsBytes, exempt)
}
