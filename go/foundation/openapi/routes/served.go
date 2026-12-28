package routes

import (
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/reflect/protodesc"
	"google.golang.org/protobuf/reflect/protoreflect"
	"google.golang.org/protobuf/reflect/protoregistry"
	"google.golang.org/protobuf/types/descriptorpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

// Of returns the route rows Build would emit for services, read from
// their linked descriptors: every classifiable google.api.http binding of each method
// of a file carrying (jsonapi.v1.service). A binding Classify rejects is skipped, as
// the generator skips an exempt one (a non-exempt one fails the generator, so a built
// table never holds it).
//
// The services' files are re-read through a descriptor set of their own, so the
// jsonapi.v1 options resolve from the files' definitions whether or not the binary
// links the annotation stubs, exactly as the generator reads a `buf build` set. A
// malformed annotation or a custom binding is the generator's error, returned
// CodeInternal. Rows are sorted as the generator sorts them. It builds a registry on
// every call: run it at boot, never per request.
func Of(services ...protoreflect.ServiceDescriptor) ([]RouteEntry, error) {
	if len(services) == 0 {
		return nil, nil
	}

	fdsBytes, err := descriptorSetOf(services)
	if err != nil {
		return nil, err
	}

	files, types, err := LoadDescriptorSet(fdsBytes)
	if err != nil {
		return nil, err
	}

	if !definesJSONAPI(types) {
		return nil, nil // no file defines the options, so none can carry them
	}

	exts, err := resolveJSONAPIExtensions(types)
	if err != nil {
		return nil, err
	}

	return exts.servicesRoutes(files, services)
}

// servicesRoutes returns the rows of every service in services, sorted.
func (x *jsonAPIExtensions) servicesRoutes(
	files *protoregistry.Files,
	services []protoreflect.ServiceDescriptor,
) ([]RouteEntry, error) {
	var out []RouteEntry

	for _, service := range services {
		rows, err := x.servedRoutes(files, service.FullName())
		if err != nil {
			return nil, err
		}

		out = append(out, rows...)
	}

	sortRouteEntries(out)

	return out, nil
}

// servedRoutes returns the rows of the service named name in files, none when its file
// is outside the JSON:API surface.
func (x *jsonAPIExtensions) servedRoutes(
	files *protoregistry.Files,
	name protoreflect.FullName,
) ([]RouteEntry, error) {
	desc, err := files.FindDescriptorByName(name)
	if err != nil {
		return nil, apperr.Wrap(err, apperr.CodeInternal, "find service "+string(name))
	}

	service, ok := desc.(protoreflect.ServiceDescriptor)
	if !ok {
		return nil, apperr.New(apperr.CodeInternal, string(name)+" is not a service")
	}

	svc, onSurface, err := ReadService(service.ParentFile(), x.svc, x.types)
	if err != nil {
		return nil, apperr.Wrap(err, apperr.CodeInternal, service.ParentFile().Path())
	}

	if !onSurface {
		return nil, nil // a plain gRPC service: the generator emits no rows for it
	}

	var out []RouteEntry

	err = visitServiceMethods(service, svc,
		func(_ Service, md protoreflect.MethodDescriptor) error {
			rows, rowErr := routeEntriesForMethod(md, x, skipUnclassifiable)

			out = append(out, rows...)

			return apperr.Wrap(rowErr, apperr.CodeInternal, string(md.FullName()))
		},
	)
	if err != nil {
		return nil, err
	}

	return out, nil
}

// definesJSONAPI reports whether types holds the (jsonapi.v1.service) definition.
func definesJSONAPI(types *protoregistry.Types) bool {
	_, err := types.FindExtensionByName(ServiceExtension)

	return err == nil
}

// skipUnclassifiable skips every unclassifiable binding: a built table holds none.
func skipUnclassifiable(string) bool { return true }

// descriptorSetOf marshals the files of services and their imports as one
// FileDescriptorSet, each file once, every import before the file that imports it.
func descriptorSetOf(services []protoreflect.ServiceDescriptor) ([]byte, error) {
	seen := map[string]bool{}

	var (
		set   descriptorpb.FileDescriptorSet
		visit func(file protoreflect.FileDescriptor)
	)

	visit = func(file protoreflect.FileDescriptor) {
		if seen[file.Path()] {
			return
		}

		seen[file.Path()] = true

		imports := file.Imports()
		for i := range imports.Len() {
			visit(imports.Get(i).FileDescriptor)
		}

		set.File = append(set.File, protodesc.ToFileDescriptorProto(file))
	}

	for _, service := range services {
		visit(service.ParentFile())
	}

	raw, err := proto.Marshal(&set)
	if err != nil {
		return nil, apperr.Wrap(
			err,
			apperr.CodeInternal,
			"marshal the service descriptors",
		)
	}

	return raw, nil
}
