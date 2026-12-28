package routes

import (
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/reflect/protodesc"
	"google.golang.org/protobuf/reflect/protoreflect"
	"google.golang.org/protobuf/reflect/protoregistry"
	"google.golang.org/protobuf/types/descriptorpb"
	"google.golang.org/protobuf/types/dynamicpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

// Full names of the JSON:API annotation extensions declared in
// contracts/proto/jsonapi/v1/annotations.proto: the generic annotation vocabulary, not
// any per-service API data.
const (
	// ServiceExtension is the full name of the file-level jsonapi.v1.service option.
	ServiceExtension = "jsonapi.v1.service"
	// ResourceExtension is the full name of the message-level jsonapi.v1.resource
	// option.
	ResourceExtension = "jsonapi.v1.resource"
	// OperationExtension is the full name of the method-level jsonapi.v1.operation
	// option.
	OperationExtension = "jsonapi.v1.operation"
)

// Service is a decoded jsonapi.v1.service file option.
type Service struct {
	// Name is the JSON:API service name (e.g. "library"), which groups files and
	// their routes into one service.
	Name string
	// BasePath is the service's REST base path (e.g. "/v1/library").
	BasePath string
}

// Resource is a decoded jsonapi.v1.resource message option: the JSON (camelCase)
// response property names a JSON:API resource is read from.
type Resource struct {
	// Type is the JSON:API `data.type` value (e.g. "users").
	Type string
	// SingleKey is the response property holding one resource; empty for a
	// collection-only resource.
	SingleKey string
	// CollectionKey is the response property holding a resource list; empty for a
	// single-only resource.
	CollectionKey string
	// PaginationKey is the response property holding pagination metadata.
	PaginationKey string
}

// LoadDescriptorSet unmarshals a marshaled FileDescriptorSet, builds its file registry,
// and returns that registry alongside a Types resolver populated with every file's
// extension definitions (resolved dynamically via dynamicpb). The jsonapi.v1
// extensions are resolved from the set's OWN definitions, so a reader never needs the
// generated Go stubs and stays repo-agnostic.
func LoadDescriptorSet(
	fdsBytes []byte,
) (*protoregistry.Files, *protoregistry.Types, error) {
	var fds descriptorpb.FileDescriptorSet

	err := proto.Unmarshal(fdsBytes, &fds)
	if err != nil {
		return nil, nil, apperr.Wrap(err, apperr.CodeInternal, "unmarshal descriptor set")
	}

	files, err := protodesc.NewFiles(&fds)
	if err != nil {
		return nil, nil, apperr.Wrap(err, apperr.CodeInternal, "build file registry")
	}

	types := &protoregistry.Types{}

	files.RangeFiles(func(fd protoreflect.FileDescriptor) bool {
		exts := fd.Extensions()
		for i := range exts.Len() {
			_ = types.RegisterExtension(dynamicpb.NewExtensionType(exts.Get(i)))
		}

		return true
	})

	return files, types, nil
}

// ReadService decodes the jsonapi.v1.service file option of fd, if present. ext is the
// option's extension type and types resolves its value.
func ReadService(
	fd protoreflect.FileDescriptor,
	ext protoreflect.ExtensionType,
	types *protoregistry.Types,
) (Service, bool, error) {
	msg, ok, err := extensionMessage(fd.Options(), ext, types)
	if err != nil || !ok {
		return Service{}, false, err
	}

	return Service{
		Name:     stringField(msg, "name"),
		BasePath: stringField(msg, "base_path"),
	}, true, nil
}

// ReadResource decodes the jsonapi.v1.resource message option of md, if present. ext
// is the option's extension type and types resolves its value.
func ReadResource(
	md protoreflect.MessageDescriptor,
	ext protoreflect.ExtensionType,
	types *protoregistry.Types,
) (Resource, bool, error) {
	msg, ok, err := extensionMessage(md.Options(), ext, types)
	if err != nil || !ok {
		return Resource{}, false, err
	}

	return Resource{
		Type:          stringField(msg, "type"),
		SingleKey:     stringField(msg, "single_key"),
		CollectionKey: stringField(msg, "collection_key"),
		PaginationKey: stringField(msg, "pagination_key"),
	}, true, nil
}

// readOperation decodes the jsonapi.v1.operation METHOD option, if present, and
// returns its `action` marker. Unlike ReadResource (a MessageOptions extension read
// from the response message), this reads a MethodOptions extension from the method's
// OWN options — reading it from the wrong descriptor would silently default every POST
// to CREATE-or-error instead of ACTION.
func readOperation(
	md protoreflect.MethodDescriptor,
	ext protoreflect.ExtensionType,
	types *protoregistry.Types,
) (bool, error) {
	msg, ok, err := extensionMessage(md.Options(), ext, types)
	if err != nil || !ok {
		return false, err
	}

	return boolField(msg, "action"), nil
}

// extensionMessage re-decodes an options message against the descriptor set's
// own type resolver and returns the message-typed extension value if set.
// protodesc.NewFiles leaves extensions that are absent from the global registry
// as unknown fields; re-marshaling preserves them and unmarshaling into a
// dynamic message with the resolver makes them readable. A dynamic message is
// used (not the concrete *descriptorpb type) because the concrete type does not
// surface a dynamically-resolved extension via HasExtension.
func extensionMessage(
	opts protoreflect.ProtoMessage,
	ext protoreflect.ExtensionType,
	types *protoregistry.Types,
) (protoreflect.Message, bool, error) {
	if opts == nil {
		return nil, false, nil
	}

	raw, err := proto.Marshal(opts)
	if err != nil {
		return nil, false, apperr.Wrap(err, apperr.CodeInternal, "marshal options")
	}

	message := dynamicpb.NewMessage(opts.ProtoReflect().Descriptor())

	var unmarshalOptions proto.UnmarshalOptions

	unmarshalOptions.Resolver = types

	err = unmarshalOptions.Unmarshal(raw, message)
	if err != nil {
		return nil, false, apperr.Wrap(err, apperr.CodeInternal, "decode options")
	}

	xd := ext.TypeDescriptor()
	if !message.Has(xd) {
		return nil, false, nil
	}

	return message.Get(xd).Message(), true, nil
}

// stringField reads a string field by its proto (snake_case) name; missing
// fields read as "".
func stringField(msg protoreflect.Message, name string) string {
	fd := msg.Descriptor().Fields().ByName(protoreflect.Name(name))
	if fd == nil {
		return ""
	}

	return msg.Get(fd).String()
}

// boolField reads a bool field by its proto (snake_case) name; a missing field
// reads as false.
func boolField(msg protoreflect.Message, name string) bool {
	fd := msg.Descriptor().Fields().ByName(protoreflect.Name(name))
	if fd == nil {
		return false
	}

	return msg.Get(fd).Bool()
}
