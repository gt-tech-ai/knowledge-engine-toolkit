package openapi

import (
	"context"
	"fmt"
	"path"
	"slices"
	"strings"

	"google.golang.org/protobuf/reflect/protoreflect"
	"google.golang.org/protobuf/reflect/protoregistry"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/openapi/routes"
)

// BuildDescriptorSet runs `buf build -o -` in protoDir and returns the marshaled
// FileDescriptorSet buf writes to stdout. `buf build` does not run gen managed mode, so
// the custom jsonapi.v1 options survive — the descriptor is what both the route-table
// generator (BuildRouteTable) and the completeness gate (CheckCompleteness) classify
// over. The bytes never touch disk.
func BuildDescriptorSet(
	ctx context.Context,
	runner interfaces.CommandRunner,
	protoDir string,
) ([]byte, error) {
	res := runner.RunBuffered(ctx, protoDir, "buf", "build", "-o", "-")
	if res.Err != nil {
		return nil, apperr.Wrap(res.Err, apperr.CodeInternal,
			"buf build descriptor: "+strings.TrimSpace(string(res.Stderr)))
	}

	return res.Stdout, nil
}

// readServiceConfigs derives the per-service JSON:API config from the
// jsonapi.v1 annotations carried in a marshaled FileDescriptorSet (produced by
// `buf build -o <file>`). It is the single-source-of-truth replacement for the
// hand-maintained knownServices map: files are grouped by the file option's
// service name (so several proto packages can merge into one service), and each
// resource's single/collection/pagination keys are merged by resource type
// across the response messages that declare them.
//
// Extensions are resolved dynamically from the descriptor set's own
// definitions, so the converter never links the generated Go stubs and stays
// repo-agnostic — it reads whatever descriptor set it is given.
//
// It returns the per-service configs (keyed by service name) and a map from
// each proto package path (e.g. "library/v1") to its service name, which the
// converter uses to route each generated swagger file to its service.
func readServiceConfigs(
	fdsBytes []byte,
) (configs map[string]serviceConfig, pkgToService map[string]string, err error) {
	files, types, err := routes.LoadDescriptorSet(fdsBytes)
	if err != nil {
		return nil, nil, err
	}

	svcExt, _ := types.FindExtensionByName(routes.ServiceExtension)
	resExt, _ := types.FindExtensionByName(routes.ResourceExtension)

	if svcExt == nil || resExt == nil {
		return nil, nil, apperr.New(
			apperr.CodeInvalidInput,
			fmt.Sprintf(
				"descriptor set is missing the %s / %s extension definitions",
				routes.ServiceExtension, routes.ResourceExtension,
			),
		)
	}

	currentConfigCollector := &configCollector{
		configs:      map[string]serviceConfig{},
		pkgToService: map[string]string{},
		svcExt:       svcExt,
		resExt:       resExt,
		types:        types,
	}

	var walkErr error

	files.RangeFiles(func(fd protoreflect.FileDescriptor) bool {
		walkErr = currentConfigCollector.addFile(fd)

		return walkErr == nil
	})

	if walkErr != nil {
		return nil, nil, walkErr
	}

	// Validate that, within each service, no two resources share a single or
	// collection key. Response matching is by property name, so a shared key
	// would make a response match more than one resource — an ambiguity the
	// (now deterministic) converter would resolve silently. Failing here surfaces
	// it loudly at config-build time.
	for svcName, cfg := range currentConfigCollector.configs {
		err := validateResourceKeys(svcName, cfg.resources)
		if err != nil {
			return nil, nil, err
		}
	}

	return currentConfigCollector.configs, currentConfigCollector.pkgToService, nil
}

// configCollector accumulates per-service configs across a descriptor walk.
type configCollector struct {
	// configs holds the per-service config built so far, keyed by service name.
	configs map[string]serviceConfig

	// pkgToService maps each proto package path to its service name.
	pkgToService map[string]string

	// svcExt is the (jsonapi.v1.service) file option.
	svcExt protoreflect.ExtensionType

	// resExt is the (jsonapi.v1.resource) message option.
	resExt protoreflect.ExtensionType

	// types resolves extension values during option decoding.
	types *protoregistry.Types
}

// addFile folds one file into the collected configs; a file without the service
// option is outside the JSON:API surface and contributes nothing.
func (c *configCollector) addFile(fileDescriptor protoreflect.FileDescriptor) error {
	svc, ok, err := routes.ReadService(fileDescriptor, c.svcExt, c.types)
	if err != nil {
		return apperr.Wrap(err, apperr.CodeInternal, fileDescriptor.Path())
	}

	if !ok {
		return nil
	}

	err = c.claimPackage(path.Dir(fileDescriptor.Path()), svc.Name)
	if err != nil {
		return err
	}

	cfg, err := c.serviceEntry(svc)
	if err != nil {
		return err
	}

	err = c.mergeFileResources(fileDescriptor, svc.Name, cfg.resources)
	if err != nil {
		return err
	}

	c.configs[svc.Name] = cfg

	return nil
}

// claimPackage records which service owns a package, rejecting a second owner.
func (c *configCollector) claimPackage(pkgPath, service string) error {
	if existing, seen := c.pkgToService[pkgPath]; seen && existing != service {
		return apperr.New(
			apperr.CodeInvalidInput,
			fmt.Sprintf(
				"package %q maps to conflicting services %q and %q",
				pkgPath, existing, service,
			),
		)
	}

	c.pkgToService[pkgPath] = service

	return nil
}

// serviceEntry returns the service's config, starting one on first sight. Every
// file mapped to a service must agree on its base path; otherwise the merged
// spec's server URL would depend on file order.
func (c *configCollector) serviceEntry(svc routes.Service) (serviceConfig, error) {
	cfg, exists := c.configs[svc.Name]
	if !exists {
		return serviceConfig{
			service:   svc.Name,
			basePath:  svc.BasePath,
			resources: map[string]resourceConfig{},
		}, nil
	}

	if cfg.basePath != svc.BasePath {
		return serviceConfig{}, apperr.New(
			apperr.CodeInvalidInput,
			fmt.Sprintf(
				"service %q declares conflicting base paths %q and %q",
				svc.Name, cfg.basePath, svc.BasePath,
			),
		)
	}

	return cfg, nil
}

// validateResourceKeys errors if two resources in a service claim the same
// non-empty single_key or collection_key (which would make property-based
// response matching ambiguous).
func validateResourceKeys(svcName string, resources map[string]resourceConfig) error {
	owner := map[string]string{} // key (JSON name) → resource type that claims it

	// Iterate in a stable order so the reported conflict is deterministic.
	types := make([]string, 0, len(resources))
	for t := range resources {
		types = append(types, t)
	}

	slices.Sort(types)

	for _, t := range types {
		currentResourceConfig := resources[t]

		err := claimResourceKey(
			owner,
			svcName,
			currentResourceConfig.singleKey,
			currentResourceConfig.resourceType,
		)
		if err != nil {
			return err
		}

		err = claimResourceKey(
			owner,
			svcName,
			currentResourceConfig.collectionKey,
			currentResourceConfig.resourceType,
		)
		if err != nil {
			return err
		}
	}

	return nil
}

// claimResourceKey records resourceType as the owner of key, rejecting a key another
// resource type already holds. An empty key claims nothing.
func claimResourceKey(owner map[string]string, svcName, key, resourceType string) error {
	if key == "" {
		return nil
	}

	if prev, taken := owner[key]; taken && prev != resourceType {
		return apperr.New(
			apperr.CodeInvalidInput,
			fmt.Sprintf(
				"service %q: resources %q and %q both claim key %q",
				svcName, prev, resourceType, key,
			),
		)
	}

	owner[key] = resourceType

	return nil
}

// ResourceKeys is the exported, output-affecting identity of a decoded JSON:API
// resource — the response-property names the converter reads when wrapping a
// response. paginationKey is omitted: it only keeps the pagination member out of a
// collection envelope's meta and is not part of a resource's identity (two resources
// may share it). It is the black-box surface over the unexported resourceConfig for
// ReadServiceConfigs and ValidateResourceKeys.
type ResourceKeys struct {
	// Type is the JSON:API data.type value (e.g. "users").
	Type string

	// SingleKey is the response property holding one resource (e.g. "user");
	// empty for collection-only resources.
	SingleKey string

	// CollectionKey is the response property holding a resource list (e.g.
	// "users"); empty for single-only resources.
	CollectionKey string
}

// ServiceView is the exported projection of a service's decoded JSON:API config:
// its REST base path and the per-resource keys the jsonapi.v1 annotations encode,
// keyed by resource type. ReadServiceConfigs returns it so callers (and black-box
// tests) can inspect the decoded contract without depending on the unexported
// serviceConfig/resourceConfig structs.
type ServiceView struct {
	// Resources holds the service's decoded JSON:API resource keys, keyed by
	// resource type.
	Resources map[string]ResourceKeys
	// BasePath is the service's REST base path (e.g. "/v1/library").
	BasePath string
}

// mergeFileResources merges every (jsonapi.v1.resource)-annotated message in fd into
// resources (keyed by resource type), failing on a type-less annotation or on keys that
// conflict with the same type declared elsewhere in the service.
func (c *configCollector) mergeFileResources(
	fileDescriptor protoreflect.FileDescriptor,
	svcName string,
	resources map[string]resourceConfig,
) error {
	msgs := fileDescriptor.Messages()
	for i := range msgs.Len() {
		err := c.mergeMessageResource(fileDescriptor, msgs.Get(i), svcName, resources)
		if err != nil {
			return err
		}
	}

	return nil
}

// mergeMessageResource merges one message's resource annotation, if it has one. A
// resource annotation without a type cannot key the resource set and would silently
// collide with other type-less ones, so it is rejected.
func (c *configCollector) mergeMessageResource(
	fileDescriptor protoreflect.FileDescriptor,
	messageDescriptor protoreflect.MessageDescriptor,
	svcName string,
	resources map[string]resourceConfig,
) error {
	resource, found, err := routes.ReadResource(messageDescriptor, c.resExt, c.types)
	if err != nil {
		return apperr.Wrap(err, apperr.CodeInternal, fileDescriptor.Path())
	}

	if !found {
		return nil
	}

	currentResourceConfig := resourceConfig{
		resourceType:  resource.Type,
		singleKey:     resource.SingleKey,
		collectionKey: resource.CollectionKey,
		paginationKey: resource.PaginationKey,
	}

	if currentResourceConfig.resourceType == "" {
		return apperr.New(
			apperr.CodeInvalidInput,
			fmt.Sprintf(
				"%s: message %q: (jsonapi.v1.resource) is missing required field 'type'",
				fileDescriptor.Path(),
				messageDescriptor.Name(),
			),
		)
	}

	merged, err := mergeResource(
		resources[currentResourceConfig.resourceType],
		currentResourceConfig,
	)
	if err != nil {
		return apperr.Wrap(
			err,
			apperr.CodeInvalidInput,
			fmt.Sprintf("service %q", svcName),
		)
	}

	resources[currentResourceConfig.resourceType] = merged

	return nil
}

// mergeResource unions the single/collection/pagination keys of annotations
// that share a resource type (e.g. the GET response declares single_key and the
// LIST response declares collection_key). Conflicting non-empty values for the
// same field are a contract error.
func mergeResource(existing, incoming resourceConfig) (resourceConfig, error) {
	if existing.resourceType == "" {
		return incoming, nil
	}

	single, err := mergeKey(
		"single_key",
		incoming.resourceType,
		existing.singleKey,
		incoming.singleKey,
	)
	if err != nil {
		return resourceConfig{}, err
	}

	collection, err := mergeKey(
		"collection_key",
		incoming.resourceType,
		existing.collectionKey,
		incoming.collectionKey,
	)
	if err != nil {
		return resourceConfig{}, err
	}

	pagination, err := mergeKey(
		"pagination_key",
		incoming.resourceType,
		existing.paginationKey,
		incoming.paginationKey,
	)
	if err != nil {
		return resourceConfig{}, err
	}

	return resourceConfig{
		resourceType:  incoming.resourceType,
		singleKey:     single,
		collectionKey: collection,
		paginationKey: pagination,
	}, nil
}

// mergeKey returns the single non-empty value, erroring on a conflict.
func mergeKey(field, resourceType, text, fileText string) (string, error) {
	switch {
	case text == "":
		return fileText, nil
	case fileText == "", text == fileText:
		return text, nil
	default:
		return "", apperr.New(
			apperr.CodeInvalidInput,
			fmt.Sprintf(
				"resource %q declares conflicting %s: %q vs %q",
				resourceType, field, text, fileText,
			),
		)
	}
}
