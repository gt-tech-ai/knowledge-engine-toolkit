package docstore

import (
	"context"
	"encoding/base64"
	"strings"

	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/reflect/protoreflect"
	"google.golang.org/protobuf/reflect/protoregistry"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// decode rebuilds the message rooted at root, reading the whole tree in batched levels.
func (k *protoKind) decode(
	ctx context.Context,
	root types.Hash,
	get Getter,
) (proto.Message, error) {
	read := newReader(get, k.domain)

	err := read.loadTree(ctx, root)
	if err != nil {
		return nil, err
	}

	msg := k.prototype.ProtoReflect().New()
	dec := &decoder{layout: k, nodes: read.nodes}

	err = dec.node(msg, root, "", 0)
	if err != nil {
		return nil, err
	}

	return msg.Interface(), nil
}

// decoder rebuilds messages from loaded nodes.
type decoder struct {
	// layout is the kind being decoded.
	layout *protoKind

	// nodes are the loaded nodes by hash.
	nodes map[types.Hash]node
}

// node fills msg from the node at hash.
func (d *decoder) node(
	msg protoreflect.Message,
	hash types.Hash,
	path string,
	depth int,
) error {
	if depth > maxDepth {
		return errNesting()
	}

	current := d.nodes[hash]

	err := d.object(msg, current.fields, depth)
	if err != nil {
		return err
	}

	err = d.children(msg, current.children, path, depth)
	if err != nil {
		return err
	}

	return d.lists(msg, current.lists, path, depth)
}

// children fills the singular child messages of msg.
func (d *decoder) children(
	msg protoreflect.Message,
	children map[string]types.Hash,
	path string,
	depth int,
) error {
	for name, child := range children {
		where := joinPath(path, name)
		desc := msg.Descriptor().Fields().ByName(protoreflect.Name(name))

		if desc == nil || !d.layout.prefixes[where] {
			return layoutError(where)
		}

		err := d.node(msg.Mutable(desc).Message(), child, where, depth+1)
		if err != nil {
			return err
		}
	}

	return nil
}

// lists fills the split lists of msg from their element nodes.
func (d *decoder) lists(
	msg protoreflect.Message,
	lists map[string][]types.Hash,
	path string,
	depth int,
) error {
	for name, hashes := range lists {
		where := joinPath(path, name)
		desc := msg.Descriptor().Fields().ByName(protoreflect.Name(name))

		if desc == nil || !d.layout.hasSplit(where) {
			return layoutError(where)
		}

		err := d.elements(msg.Mutable(desc).List(), hashes, where, depth)
		if err != nil {
			return err
		}
	}

	return nil
}

// elements appends the message each element node encodes to list.
func (d *decoder) elements(
	list protoreflect.List,
	hashes []types.Hash,
	where string,
	depth int,
) error {
	for _, hash := range hashes {
		element := list.NewElement()

		err := d.node(element.Message(), hash, where, depth+1)
		if err != nil {
			return err
		}

		list.Append(element)
	}

	return nil
}

// layoutError reports a node that does not follow the kind's split layout.
func layoutError(where string) error {
	return apperr.New(apperr.CodeInvalidInput,
		"docstore: node member "+where+" does not follow the kind's layout")
}

// object fills msg from a JSON object of its fields.
func (d *decoder) object(
	msg protoreflect.Message,
	fields map[string]any,
	depth int,
) error {
	if depth > maxDepth {
		return errNesting()
	}

	for name, raw := range fields {
		err := d.member(msg, name, raw, depth)
		if err != nil {
			return err
		}
	}

	return nil
}

// member sets one named member of msg: its unknown fields, an extension or a field.
func (d *decoder) member(
	msg protoreflect.Message,
	name string,
	raw any,
	depth int,
) error {
	if name == unknownMember {
		return setUnknown(msg, raw)
	}

	desc, err := fieldFor(msg, name)
	if err != nil {
		return err
	}

	return d.field(msg, desc, raw, depth)
}

// setUnknown restores a message's unknown fields from their base64 wire bytes.
func setUnknown(msg protoreflect.Message, raw any) error {
	text, ok := raw.(string)
	if !ok {
		return invalidValue(unknownMember)
	}

	data, err := base64.StdEncoding.DecodeString(text)
	if err != nil {
		return invalidNumber(err)
	}

	msg.SetUnknown(data)

	return nil
}

// fieldFor resolves a node member name to a field of msg: an extension for a bracketed
// name, else the declared field.
func fieldFor(
	msg protoreflect.Message,
	name string,
) (protoreflect.FieldDescriptor, error) {
	if strings.HasPrefix(name, "[") && strings.HasSuffix(name, "]") {
		ext, err := protoregistry.GlobalTypes.FindExtensionByName(
			protoreflect.FullName(name[1 : len(name)-1]))
		if err != nil || ext.TypeDescriptor().ContainingMessage().FullName() !=
			msg.Descriptor().FullName() {
			return nil, apperr.New(apperr.CodeInvalidInput,
				"docstore: unknown extension "+name)
		}

		return ext.TypeDescriptor(), nil
	}

	desc := msg.Descriptor().Fields().ByName(protoreflect.Name(name))
	if desc == nil {
		return nil, apperr.New(apperr.CodeInvalidInput, "docstore: unknown field "+name)
	}

	return desc, nil
}

// field sets one field of msg from its JSON value.
func (d *decoder) field(
	msg protoreflect.Message,
	desc protoreflect.FieldDescriptor,
	raw any,
	depth int,
) error {
	switch {
	case desc.IsMap():
		return d.mapField(msg.Mutable(desc).Map(), desc, raw, depth)
	case desc.IsList():
		return d.listField(msg.Mutable(desc).List(), desc, raw, depth)
	default:
		val, err := d.single(desc, raw, msg.NewField(desc), depth)
		if err != nil {
			return err
		}

		msg.Set(desc, val)

		return nil
	}
}

// listField fills a repeated field held inline from its JSON array.
func (d *decoder) listField(
	list protoreflect.List,
	desc protoreflect.FieldDescriptor,
	raw any,
	depth int,
) error {
	items, ok := raw.([]any)
	if !ok {
		return invalidValue(string(desc.Name()))
	}

	for _, item := range items {
		val, err := d.single(desc, item, list.NewElement(), depth)
		if err != nil {
			return err
		}

		list.Append(val)
	}

	return nil
}

// mapField fills a map field from its {k, v} entries.
func (d *decoder) mapField(
	entries protoreflect.Map,
	desc protoreflect.FieldDescriptor,
	raw any,
	depth int,
) error {
	items, ok := raw.([]any)
	if !ok {
		return invalidValue(string(desc.Name()))
	}

	for _, item := range items {
		err := d.mapEntry(entries, desc, item, depth)
		if err != nil {
			return err
		}
	}

	return nil
}

// mapEntry reads one {k, v} entry into a map.
func (d *decoder) mapEntry(
	entries protoreflect.Map,
	desc protoreflect.FieldDescriptor,
	item any,
	depth int,
) error {
	pair, ok := item.(map[string]any)
	if !ok {
		return invalidValue(string(desc.Name()))
	}

	key, err := d.single(desc.MapKey(), pair["k"], protoreflect.ValueOf(nil), depth)
	if err != nil {
		return err
	}

	val, err := d.single(desc.MapValue(), pair["v"], entries.NewValue(), depth)
	if err != nil {
		return err
	}

	entries.Set(key.MapKey(), val)

	return nil
}

// single reads one scalar or message value of desc from JSON; fresh is the new empty
// value a message fills.
func (d *decoder) single(
	desc protoreflect.FieldDescriptor,
	raw any,
	fresh protoreflect.Value,
	depth int,
) (protoreflect.Value, error) {
	if desc.Message() != nil {
		obj, ok := raw.(map[string]any)
		if !ok {
			return protoreflect.ValueOf(nil), invalidValue(string(desc.Name()))
		}

		return fresh, d.object(fresh.Message(), obj, depth+1)
	}

	decode, ok := d.layout.scalars.decode[desc.Kind()]
	if !ok {
		return protoreflect.ValueOf(nil), invalidValue(string(desc.Name()))
	}

	return decode(raw)
}
