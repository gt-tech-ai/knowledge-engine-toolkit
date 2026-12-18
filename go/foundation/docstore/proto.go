package docstore

import (
	"encoding/base64"
	"encoding/json"
	"slices"
	"strconv"
	"strings"

	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/reflect/protoreflect"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/cas"
)

const (
	// unknownMember is the field key that carries a message's unknown fields as
	// base64 wire bytes; no proto field name starts with a dollar sign.
	unknownMember = "$unknown"

	// bytesMember wraps the base64 bytes of a string that is not valid UTF-8.
	bytesMember = "$b64"

	// pathSep separates the names of a dotted path.
	pathSep = "."
)

// protoKind is the layout of one generic protobuf kind.
type protoKind struct {
	// prototype is an empty message of the kind's type.
	prototype proto.Message

	// splits are the repeated message fields stored as child nodes, by dotted path.
	splits map[string]SplitField

	// prefixes are the singular message fields that lead to a split, by dotted path;
	// each is stored as a child node.
	prefixes map[string]bool

	// scalars converts the values of the non-message kinds.
	scalars scalarCodec

	// domain is the kind's hash domain.
	domain types.Domain
}

// NewProtoKind returns the kind that stores any protobuf message type as
// content-addressed nodes, read through protoreflect, under the domain
// "<name>/v<version>". Each node holds a message's populated fields as canonical JSON
// (64-bit integers as decimal strings, bytes as base64, non-finite floats as
// "NaN"/"Infinity", extension and unknown fields kept), except the split fields, whose
// elements become child nodes. prototype fixes the message type. A name or version that
// cannot form a domain, a nil prototype, or a split that does not name a repeated
// message field (a nested path must pass through split repeated fields and singular
// messages, a key must be a scalar field of the element) is CodeInvalidInput.
func NewProtoKind(
	name string,
	version int,
	prototype proto.Message,
	split ...SplitField,
) (Kind, error) {
	domain := types.Domain(name + "/v" + strconv.Itoa(version))

	if name == "" || version < 1 || prototype == nil || domain.Validate() != nil {
		return Kind{}, apperr.New(
			apperr.CodeInvalidInput,
			"docstore: a proto kind needs a name, a version of at least 1 and a prototype",
		)
	}

	layout := &protoKind{
		prototype: prototype, domain: domain, scalars: newScalarCodec(),
		splits: map[string]SplitField{}, prefixes: map[string]bool{},
	}

	err := layout.addSplits(split)
	if err != nil {
		return Kind{}, err
	}

	return Kind{
		Encode: layout.encode, Decode: layout.decode, Validate: layout.check,
		Name: name, Domain: domain, Refs: nil, ValidateSave: nil, RollbackRefs: nil,
	}, nil
}

// addSplits records the splits and checks each against the prototype's descriptor.
func (k *protoKind) addSplits(split []SplitField) error {
	for _, field := range split {
		if field.Path == "" || k.hasSplit(field.Path) {
			return apperr.New(apperr.CodeInvalidInput,
				"docstore: split path is empty or repeated: "+field.Path)
		}

		k.splits[field.Path] = field
	}

	for _, field := range split {
		err := k.resolve(field)
		if err != nil {
			return err
		}
	}

	return nil
}

// resolve checks one split against the prototype's descriptor and records the
// singular messages on its way as prefixes.
func (k *protoKind) resolve(field SplitField) error {
	desc := k.prototype.ProtoReflect().Descriptor()
	segments := strings.Split(field.Path, pathSep)

	for idx := range segments {
		var err error

		desc, err = k.segment(desc, segments[:idx+1], idx == len(segments)-1)
		if err != nil {
			return err
		}
	}

	return checkKey(desc, field)
}

// segment checks the last name of walked within desc and returns the message type it
// leads to.
func (k *protoKind) segment(
	desc protoreflect.MessageDescriptor,
	walked []string,
	last bool,
) (protoreflect.MessageDescriptor, error) {
	where := strings.Join(walked, pathSep)
	member := desc.Fields().ByName(protoreflect.Name(walked[len(walked)-1]))

	if member == nil || member.Message() == nil || member.IsMap() {
		return nil, apperr.New(apperr.CodeInvalidInput,
			"docstore: split "+where+" is not a message field")
	}

	err := k.checkPosition(member, where, last)
	if err != nil {
		return nil, err
	}

	return member.Message(), nil
}

// checkPosition checks a split's field: the last must be repeated, one before it must
// be a split list or a singular message (which becomes a child node).
func (k *protoKind) checkPosition(
	member protoreflect.FieldDescriptor,
	where string,
	last bool,
) error {
	switch {
	case last && !member.IsList():
		return apperr.New(apperr.CodeInvalidInput,
			"docstore: split "+where+" is not a repeated field")
	case !last && member.IsList() && !k.hasSplit(where):
		return apperr.New(apperr.CodeInvalidInput,
			"docstore: split passes through unsplit list "+where)
	case !last && !member.IsList():
		k.prefixes[where] = true
	default:
	}

	return nil
}

// hasSplit reports whether path is itself a split.
func (k *protoKind) hasSplit(path string) bool {
	_, ok := k.splits[path]

	return ok
}

// checkKey requires a split's key to be a singular scalar field of the element.
func checkKey(element protoreflect.MessageDescriptor, field SplitField) error {
	if field.Key == "" {
		return nil
	}

	member := element.Fields().ByName(protoreflect.Name(field.Key))
	if member == nil || member.Message() != nil || member.IsList() {
		return apperr.New(apperr.CodeInvalidInput,
			"docstore: split "+field.Path+" key "+field.Key+" is not a scalar field")
	}

	return nil
}

// check refuses a document of another message type.
func (k *protoKind) check(msg proto.Message) error {
	want := k.prototype.ProtoReflect().Descriptor().FullName()

	if msg == nil || !msg.ProtoReflect().IsValid() ||
		msg.ProtoReflect().Descriptor().FullName() != want {
		return apperr.New(apperr.CodeInvalidInput,
			"docstore: the document is not a "+string(want))
	}

	return nil
}

// encoder accumulates the nodes of one encoding.
type encoder struct {
	// layout is the kind being encoded.
	layout *protoKind

	// bodies collects every node by hash.
	bodies map[types.Hash][]byte
}

// encode splits msg into nodes.
func (k *protoKind) encode(msg proto.Message) (Tree, error) {
	err := k.check(msg)
	if err != nil {
		return Tree{}, err
	}

	enc := &encoder{layout: k, bodies: map[types.Hash][]byte{}}

	root, err := enc.node(msg.ProtoReflect(), "", 0)
	if err != nil {
		return Tree{}, err
	}

	return Tree{Bodies: enc.bodies, Root: root}, nil
}

// errNesting is the error for a document nested past maxDepth.
func errNesting() error {
	return apperr.New(apperr.CodeInvalidInput,
		"docstore: document nesting exceeds max depth")
}

// node encodes one message as a node and returns its hash; path is the message's
// dotted position, used to find its splits.
func (e *encoder) node(
	msg protoreflect.Message,
	path string,
	depth int,
) (types.Hash, error) {
	if depth > maxDepth {
		return types.Hash{}, errNesting()
	}

	wire := nodeWire{
		Fields: map[string]any{}, Children: map[string]string{},
		Lists: map[string][]string{}, Keys: map[string]string{}, Kind: "",
	}

	var err error

	msg.Range(func(desc protoreflect.FieldDescriptor, val protoreflect.Value) bool {
		err = e.member(&wire, path, desc, val, depth)

		return err == nil
	})

	if err != nil {
		return types.Hash{}, err
	}

	putUnknown(wire.Fields, msg)

	return e.store(&wire)
}

// store writes a node's canonical body and returns its hash.
func (e *encoder) store(wire *nodeWire) (types.Hash, error) {
	raw, err := json.Marshal(wire)
	if err != nil {
		return types.Hash{}, apperr.Wrap(err, apperr.CodeInvalidInput,
			"docstore: encode node")
	}

	body, err := cas.Canonical(raw)
	if err != nil {
		return types.Hash{}, err
	}

	hash := cas.Sum(e.layout.domain, body)

	e.bodies[hash] = body

	return hash, nil
}

// putUnknown records msg's unknown fields, if it has any, as a member.
func putUnknown(members map[string]any, msg protoreflect.Message) {
	if unknown := msg.GetUnknown(); len(unknown) > 0 {
		members[unknownMember] = base64.StdEncoding.EncodeToString(unknown)
	}
}

// member files one populated field into the node: as a list of children, a child, or
// an inline value.
func (e *encoder) member(
	wire *nodeWire,
	path string,
	desc protoreflect.FieldDescriptor,
	val protoreflect.Value,
	depth int,
) error {
	name := memberName(desc)
	where := joinPath(path, name)

	if split, ok := e.layout.splits[where]; ok && !desc.IsExtension() {
		return e.list(wire, name, where, split, val.List(), depth)
	}

	if e.layout.prefixes[where] && !desc.IsExtension() {
		hash, err := e.node(val.Message(), where, depth+1)

		wire.Children[name] = hash.String()

		return err
	}

	out, err := e.value(desc, val, depth)

	wire.Fields[name] = out

	return err
}

// list stores each element of a split list as a child node.
func (e *encoder) list(
	wire *nodeWire,
	name, where string,
	split SplitField,
	elements protoreflect.List,
	depth int,
) error {
	hashes := make([]string, 0, elements.Len())

	for idx := range elements.Len() {
		hash, err := e.node(elements.Get(idx).Message(), where, depth+1)
		if err != nil {
			return err
		}

		hashes = append(hashes, hash.String())
	}

	wire.Lists[name] = hashes
	if split.Key != "" {
		wire.Keys[name] = split.Key
	}

	return nil
}

// memberName is a field's key in a node: its name, or its full name in brackets for an
// extension.
func memberName(desc protoreflect.FieldDescriptor) string {
	if desc.IsExtension() {
		return "[" + string(desc.FullName()) + "]"
	}

	return string(desc.Name())
}

// joinPath appends a member name to a dotted path.
func joinPath(path, name string) string {
	if path == "" {
		return name
	}

	return path + pathSep + name
}

// value renders a populated field as a JSON value.
func (e *encoder) value(
	desc protoreflect.FieldDescriptor,
	val protoreflect.Value,
	depth int,
) (any, error) {
	switch {
	case desc.IsMap():
		return e.mapValue(desc, val.Map(), depth)
	case desc.IsList():
		return e.listValue(desc, val.List(), depth)
	default:
		return e.single(desc, val, depth)
	}
}

// listValue renders a repeated field held inline as a JSON array.
func (e *encoder) listValue(
	desc protoreflect.FieldDescriptor,
	list protoreflect.List,
	depth int,
) (any, error) {
	out := make([]any, 0, list.Len())

	for idx := range list.Len() {
		item, err := e.single(desc, list.Get(idx), depth)
		if err != nil {
			return nil, err
		}

		out = append(out, item)
	}

	return out, nil
}

// mapEntry is one rendered map entry with its sort key.
type mapEntry struct {
	// item is the {k, v} object.
	item map[string]any

	// key is the key's JSON text, the sort key.
	key string
}

// mapValue renders a map field as a list of {k, v} entries sorted by key, so the
// encoding does not depend on iteration order and any scalar key type fits.
func (e *encoder) mapValue(
	desc protoreflect.FieldDescriptor,
	entries protoreflect.Map,
	depth int,
) (any, error) {
	items := make([]mapEntry, 0, entries.Len())

	var err error

	entries.Range(func(key protoreflect.MapKey, val protoreflect.Value) bool {
		var entry mapEntry

		entry, err = e.mapEntry(desc, key.Value(), val, depth)
		items = append(items, entry)

		return err == nil
	})

	if err != nil {
		return nil, err
	}

	slices.SortFunc(
		items,
		func(a, b mapEntry) int { return strings.Compare(a.key, b.key) },
	)

	out := make([]any, 0, len(items))
	for _, item := range items {
		out = append(out, item.item)
	}

	return out, nil
}

// mapEntry renders one entry of a map field.
func (e *encoder) mapEntry(
	desc protoreflect.FieldDescriptor,
	key, val protoreflect.Value,
	depth int,
) (mapEntry, error) {
	keyOut, err := e.single(desc.MapKey(), key, depth)
	if err != nil {
		return mapEntry{}, err
	}

	valOut, err := e.single(desc.MapValue(), val, depth)
	if err != nil {
		return mapEntry{}, err
	}

	text, err := json.Marshal(keyOut)
	if err != nil {
		return mapEntry{}, apperr.Wrap(err, apperr.CodeInvalidInput,
			"docstore: encode map key")
	}

	return mapEntry{
		item: map[string]any{"k": keyOut, "v": valOut},
		key:  string(text),
	}, nil
}

// single renders one scalar or message value of a field.
func (e *encoder) single(
	desc protoreflect.FieldDescriptor,
	val protoreflect.Value,
	depth int,
) (any, error) {
	if desc.Message() != nil {
		return e.object(val.Message(), depth+1)
	}

	encode, ok := e.layout.scalars.encode[desc.Kind()]
	if !ok {
		return nil, apperr.New(
			apperr.CodeInvalidInput,
			"docstore: unsupported field kind",
		)
	}

	return encode(val), nil
}

// object renders a message held inline as a JSON object of its populated fields.
func (e *encoder) object(msg protoreflect.Message, depth int) (any, error) {
	if depth > maxDepth {
		return nil, errNesting()
	}

	out := map[string]any{}

	var err error

	msg.Range(func(desc protoreflect.FieldDescriptor, val protoreflect.Value) bool {
		out[memberName(desc)], err = e.value(desc, val, depth)

		return err == nil
	})

	if err != nil {
		return nil, err
	}

	putUnknown(out, msg)

	return out, nil
}
