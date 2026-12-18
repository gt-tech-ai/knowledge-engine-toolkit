package unit_test

import (
	"context"
	"maps"
	"math"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"
	"google.golang.org/protobuf/encoding/protowire"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/descriptorpb"
	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/cas"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/docstore"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

const (
	// dsScope is the document scope the store tests save under.
	dsScope = "doc-1"
	// dsKindName is the kind name of the descriptor fixture kind.
	dsKindName = "descriptor"
	// dsMessageList is the split list of the fixture kind.
	dsMessageList = "message_type"
	// dsWidget, dsGadget, dsGizmo and dsAdded name the fixture messages.
	dsWidget = "Widget"
	dsGadget = "Gadget"
	dsGizmo  = "Gizmo"
	dsAdded  = "Added"
	dsGone   = "Gone"
	// dsExtraField is a field the edited fixtures add.
	dsExtraField = "extra"
	// dsFailFormat labels an assertion with the case and the error.
	dsFailFormat = "%s: %v"
	// dsEpoch is the time of the first fixture commit.
	dsEpoch = "2026-10-01T09:00:00Z"
	// dsOffsetTime is a commit time with a zone offset.
	dsOffsetTime = "2026-01-02T03:04:05.000000006+01:00"
	// dsFraction is a double that has no short binary form.
	dsFraction = 0.1
	// dsUnknownTag and dsUnknownValue make a field no descriptor declares.
	dsUnknownTag   = 9999
	dsUnknownValue = 7
	// dsMessageCount is how many messages the locality fixture holds.
	dsMessageCount = 3
	// dsStableMessages is how many unchanged messages the diff fixture holds.
	dsStableMessages = 50
	// dsPageSize and dsWidePage are the page sizes the history tests use.
	dsPageSize = 3
	dsWidePage = 5
	// dsMaxReads is how many reads a diff may make: one per level plus the keys.
	dsMaxReads = 2
	// dsPathNodes is the nodes an edit re-addresses: the edited message and the root.
	dsPathNodes = 2
	// dsRepeats is how many times a mocked call repeats.
	dsRepeats = 3
	// dsLetters is the length of the alphabet the stable message names cycle through.
	dsLetters = 26
	// dsParentSeed, dsWinnerSeed and dsUnknownSeed are made-up commit hashes.
	dsParentSeed  = 1
	dsWinnerSeed  = 9
	dsUnknownSeed = 7
)

// dsProtoKind builds the fixture kind: a FileDescriptorProto whose message_type list is
// split into child nodes keyed by name.
func dsProtoKind(tb testing.TB, extra ...docstore.SplitField) *docstore.Kind {
	tb.Helper()

	split := append(
		[]docstore.SplitField{{Path: dsMessageList, Key: textName}},
		extra...,
	)

	kind, err := docstore.NewProtoKind(
		dsKindName, 1, new(descriptorpb.FileDescriptorProto), split...,
	)
	require.NoError(tb, err)

	return &kind
}

// dsMessage builds one message type with the named fields.
func dsMessage(name string, fields ...string) *descriptorpb.DescriptorProto {
	msg := new(descriptorpb.DescriptorProto)

	msg.Name = new(name)

	var number int32

	for _, field := range fields {
		number++

		item := new(descriptorpb.FieldDescriptorProto)

		item.Name = new(field)
		item.Number = new(number)

		msg.Field = append(msg.Field, item)
	}

	return msg
}

// dsFile builds a file holding the given messages.
func dsFile(messages ...*descriptorpb.DescriptorProto) *descriptorpb.FileDescriptorProto {
	file := new(descriptorpb.FileDescriptorProto)

	file.Name = new("widgets.proto")
	file.Package = new("shop")
	file.MessageType = messages

	return file
}

// dsRichFile builds a file that exercises every value shape the codec writes: 64-bit
// integers, non-finite doubles, bytes, a string that is not UTF-8, an enum, an empty
// nested message and an unknown field.
func dsRichFile() *descriptorpb.FileDescriptorProto {
	file := dsFile(dsMessage(dsWidget, textID, textLabel), dsMessage(dsGadget, textID))

	wide := new(descriptorpb.UninterpretedOption)

	wide.PositiveIntValue = new(uint64(math.MaxUint64))
	wide.NegativeIntValue = new(int64(math.MinInt64))
	wide.DoubleValue = new(math.Inf(-1))
	wide.StringValue = []byte{}
	wide.AggregateValue = new("\xff\xfe")

	odd := new(descriptorpb.UninterpretedOption)

	odd.DoubleValue = new(dsFraction)
	odd.StringValue = []byte("\x00\xff")

	file.Options = new(descriptorpb.FileOptions)
	file.Options.UninterpretedOption = []*descriptorpb.UninterpretedOption{wide, odd}

	label := file.GetMessageType()[0].GetField()[0]

	label.Label = descriptorpb.FieldDescriptorProto_LABEL_OPTIONAL.Enum()
	file.GetMessageType()[0].GetField()[1].Options = new(descriptorpb.FieldOptions)

	unknown := protowire.AppendTag(nil, dsUnknownTag, protowire.VarintType)
	file.ProtoReflect().SetUnknown(protowire.AppendVarint(unknown, dsUnknownValue))

	return file
}

// dsBodies serves a Getter from a map of node bodies.
func dsBodies(bodies map[types.Hash][]byte) docstore.Getter {
	return docstore.TreeGetter(docstore.Tree{Root: types.Hash{}, Bodies: bodies})
}

// dsClock parses a fixture time.
func dsClock(tb testing.TB, text string) time.Time {
	tb.Helper()

	at, err := time.Parse(time.RFC3339Nano, text)
	require.NoError(tb, err)

	return at
}

// dsEncode encodes doc with kind and fails the test on error.
func dsEncode(tb testing.TB, kind *docstore.Kind, doc proto.Message) docstore.Tree {
	tb.Helper()

	tree, err := kind.Encode(doc)
	require.NoError(tb, err)

	return tree
}

// dsDecode decodes root from tree and fails the test on error.
func dsDecode(tb testing.TB, kind *docstore.Kind, tree docstore.Tree) proto.Message {
	tb.Helper()

	doc, err := kind.Decode(context.Background(), tree.Root, docstore.TreeGetter(tree))
	require.NoError(tb, err)

	return doc
}

// dsRegistry returns a registry holding kind.
func dsRegistry(tb testing.TB, kind *docstore.Kind) *docstore.Registry {
	tb.Helper()

	registry := docstore.NewRegistry()
	require.NoError(tb, registry.Register(kind))

	return registry
}

// TestDocstore_RegistryRegistersAndRefuses tests Registry.
//
// Why this test is important:
//   - A store resolves every save and read by kind name; a duplicate name would let one
//     deployment write a document with another's encoding, and an unknown one must be
//     a clear miss rather than a nil dereference.
//
// What it tests:
//   - A registered kind is found by name.
//   - Registering the same name again is CodeInvalidInput.
//   - An unknown name is CodeNotFound.
//   - A kind with no Encode, no Decode or an invalid domain is CodeInvalidInput.
//   - A kind that lists the draft ref as one of its own is CodeInvalidInput.
func TestDocstore_RegistryRegistersAndRefuses(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)
	registry := dsRegistry(t, kind)

	found, err := registry.Kind(dsKindName)
	require.NoError(t, err)
	assert.Equal(t, kind.Domain, found.Domain)
	assert.Equal(t, types.Domain("descriptor/v1"), kind.Domain)

	err = registry.Register(kind)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "duplicate: %v", err)

	_, err = registry.Kind(textNope)
	assert.True(t, apperr.Is(err, apperr.CodeNotFound), "unknown: %v", err)

	noEncode := *kind

	noEncode.Name, noEncode.Encode = "no-encode", nil

	noDecode := *kind

	noDecode.Name, noDecode.Decode = "no-decode", nil

	badDomain := *kind

	badDomain.Name, badDomain.Domain = "bad-domain", ""

	badRef := *kind

	badRef.Name, badRef.Refs = "bad-ref", []string{docstore.RefDraft}

	for _, bad := range []docstore.Kind{noEncode, noDecode, badDomain, badRef} {
		err = registry.Register(&bad)
		assert.True(
			t,
			apperr.Is(err, apperr.CodeInvalidInput),
			dsFailFormat,
			bad.Name,
			err,
		)
	}
}

// TestDocstore_ProtoKindRefusesBadLayouts tests NewProtoKind's checks.
//
// Why this test is important:
//   - The split layout decides every stored hash; a path that names no list, or a
//     key that is not a plain field, would store documents nobody can diff, so the kind
//     must refuse at boot rather than on the first save.
//
// What it tests:
//   - An empty name, a zero version, a nil prototype, an empty path, an unknown field,
//     a scalar field, a singular message, a duplicate path, an unknown key, a message
//     key and a nested split whose parent list is not split are each CodeInvalidInput.
func TestDocstore_ProtoKindRefusesBadLayouts(t *testing.T) {
	t.Parallel()

	proto1 := new(descriptorpb.FileDescriptorProto)
	split := func(path, key string) docstore.SplitField {
		return docstore.SplitField{Path: path, Key: key}
	}
	cases := map[string]func() (docstore.Kind, error){
		"empty name": func() (docstore.Kind, error) {
			return docstore.NewProtoKind("", 1, proto1)
		},
		"zero version": func() (docstore.Kind, error) {
			return docstore.NewProtoKind(textK, 0, proto1)
		},
		"nil prototype": func() (docstore.Kind, error) {
			return docstore.NewProtoKind(textK, 1, nil)
		},
		"empty path": func() (docstore.Kind, error) {
			return docstore.NewProtoKind(textK, 1, proto1, split("", ""))
		},
		"unknown field": func() (docstore.Kind, error) {
			return docstore.NewProtoKind(textK, 1, proto1, split(textNope, ""))
		},
		"scalar field": func() (docstore.Kind, error) {
			return docstore.NewProtoKind(textK, 1, proto1, split(textName, ""))
		},
		"singular message": func() (docstore.Kind, error) {
			return docstore.NewProtoKind(textK, 1, proto1, split("options", ""))
		},
		"duplicate path": func() (docstore.Kind, error) {
			return docstore.NewProtoKind(textK, 1, proto1,
				split(dsMessageList, ""), split(dsMessageList, ""))
		},
		"unknown key": func() (docstore.Kind, error) {
			return docstore.NewProtoKind(textK, 1, proto1, split(dsMessageList, textNope))
		},
		"message key": func() (docstore.Kind, error) {
			return docstore.NewProtoKind(
				textK,
				1,
				proto1,
				split(dsMessageList, "options"),
			)
		},
		"unsplit parent": func() (docstore.Kind, error) {
			return docstore.NewProtoKind(
				textK,
				1,
				proto1,
				split(dsMessageList+".field", ""),
			)
		},
	}

	for name, build := range cases {
		_, err := build()
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), dsFailFormat, name, err)
	}
}

// TestDocstore_EncodeDecodeRoundTrips tests the generic protoreflect codec.
//
// Why this test is important:
//   - A saved document must read back exactly: a value lost in the node encoding (a
//     64-bit integer through a float, a non-UTF-8 string through JSON, an unknown field)
//     is silent data loss in a versioned record.
//
// What it tests:
//   - For a split descriptor kind, a nested-split kind and a split-free map-and-oneof
//     kind, Decode(Encode(doc)) is proto.Equal to doc, including 64-bit and non-finite
//     numbers, bytes, non-UTF-8 strings, an enum, an empty message and unknown fields.
//   - Encoding is deterministic: the same document has the same root.
//   - A document of another message type is CodeInvalidInput.
func TestDocstore_EncodeDecodeRoundTrips(t *testing.T) {
	t.Parallel()

	nested := dsProtoKind(
		t,
		docstore.SplitField{Path: dsMessageList + ".field", Key: textName},
	)

	structKind, err := docstore.NewProtoKind("struct", 1, new(structpb.Struct))
	require.NoError(t, err)

	value, err := structpb.NewStruct(map[string]any{
		"n": dsFraction, "s": "text", "b": true, "none": nil,
		"list": []any{"two", map[string]any{"deep": []any{}}},
	})
	require.NoError(t, err)

	cases := map[string]struct {
		doc  proto.Message
		kind *docstore.Kind
	}{
		"split":        {kind: dsProtoKind(t), doc: dsRichFile()},
		"nested split": {kind: nested, doc: dsRichFile()},
		"empty": {
			kind: dsProtoKind(t),
			doc:  new(descriptorpb.FileDescriptorProto),
		},
		"maps": {kind: &structKind, doc: value},
	}

	for name, tc := range cases {
		tree := dsEncode(t, tc.kind, tc.doc)
		assert.True(t, proto.Equal(tc.doc, dsDecode(t, tc.kind, tree)), name)
		assert.Equal(t, tree.Root, dsEncode(t, tc.kind, tc.doc).Root, name)
	}

	_, err = dsProtoKind(t).Encode(value)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "wrong type: %v", err)
}

// TestDocstore_DecodeVerifiesNodes tests that Decode re-hashes what it reads.
//
// Why this test is important:
//   - A store row altered at rest, or a getter that serves the wrong body, must not
//     decode into a plausible document: the address is the proof of the content.
//
// What it tests:
//   - A node missing from the getter is CodeNotFound.
//   - A node whose body does not hash to its address is CodeInternal.
//   - A node whose body is not a node is CodeInvalidInput.
func TestDocstore_DecodeVerifiesNodes(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)
	tree := dsEncode(t, kind, dsFile(dsMessage(dsWidget, textID)))

	var child types.Hash

	for hash := range tree.Bodies {
		if hash != tree.Root {
			child = hash
		}
	}

	decode := func(bodies map[types.Hash][]byte) error {
		get := docstore.TreeGetter(docstore.Tree{Root: tree.Root, Bodies: bodies})
		_, err := kind.Decode(context.Background(), tree.Root, get)

		return err
	}

	missing := map[types.Hash][]byte{tree.Root: tree.Bodies[tree.Root]}
	assert.True(t, apperr.Is(decode(missing), apperr.CodeNotFound))

	altered := map[types.Hash][]byte{
		tree.Root: tree.Bodies[tree.Root],
		child:     []byte(`{"fields":{"name":"Other"}}`),
	}
	assert.True(t, apperr.Is(decode(altered), apperr.CodeInternal))

	garbled := []byte(`[1]`)
	bad := map[types.Hash][]byte{tree.Root: garbled}
	assert.True(t, apperr.Is(decode(bad), apperr.CodeInternal),
		"a body that does not hash to the root")

	notNode := cas.Sum(kind.Domain, garbled)
	_, err := kind.Decode(context.Background(), notNode,
		docstore.TreeGetter(docstore.Tree{
			Root:   notNode,
			Bodies: map[types.Hash][]byte{notNode: garbled},
		}))
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "not a node: %v", err)
}

// TestDocstore_OneChildChangesOnlyItsPath tests the locality of the encoding.
//
// Why this test is important:
//   - Locality is what makes a 10,000-case document cheap to save and diff: one edited
//     case must re-address only the nodes on its path, or every save rewrites the lot.
//
// What it tests:
//   - Changing one message re-addresses exactly that message's node and the root.
//   - Reordering the split list re-addresses only the root: every message node keeps
//     its hash.
func TestDocstore_OneChildChangesOnlyItsPath(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)
	base := dsEncode(t, kind, dsFile(
		dsMessage(
			dsWidget,
			textID,
		),
		dsMessage(dsGadget, textID),
		dsMessage(dsGizmo, textID),
	))
	edited := dsEncode(t, kind, dsFile(
		dsMessage(dsWidget, textID, dsExtraField), dsMessage(dsGadget, textID),
		dsMessage(dsGizmo, textID),
	))
	reordered := dsEncode(t, kind, dsFile(
		dsMessage(
			dsGizmo,
			textID,
		),
		dsMessage(dsWidget, textID),
		dsMessage(dsGadget, textID),
	))

	assert.Len(t, base.Bodies, dsMessageCount+1)
	assert.Len(t, dsNew(base, edited), dsPathNodes, "the edited message and the root")
	assert.Equal(t, []types.Hash{reordered.Root}, dsNew(base, reordered))
}

// dsNew lists the hashes of next that base does not have.
func dsNew(base, next docstore.Tree) []types.Hash {
	var out []types.Hash

	for hash := range next.Bodies {
		if _, ok := base.Bodies[hash]; !ok {
			out = append(out, hash)
		}
	}

	return out
}

// FuzzDocstore_RoundTrip tests the codec against inputs nobody hand-picked.
//
// Why this test is important:
//   - A versioned store promises that what was saved is what is read; the corpus of
//     hand-written documents cannot cover every wire shape (odd unknown fields,
//     extension-range bytes, deep nesting), so arbitrary descriptor bytes try to break
//     the promise.
//
// What it tests:
//   - For any bytes that parse as a FileDescriptorProto, Encode either refuses with
//     CodeInvalidInput (nesting past the bound) or Decode returns a proto.Equal document.
//   - Re-encoding the decoded document yields the same root.
//   - Locality: appending one message keeps every existing node and changes the root.
func FuzzDocstore_RoundTrip(f *testing.F) {
	for _, doc := range []*descriptorpb.FileDescriptorProto{
		dsRichFile(),
		dsFile(
			dsMessage(dsWidget, textX, textID),
			dsMessage(dsGadget),
			dsMessage(dsWidget, textName),
		),
		dsFile(),
		new(descriptorpb.FileDescriptorProto),
	} {
		raw, err := proto.Marshal(doc)
		require.NoError(f, err)
		f.Add(raw)
	}

	f.Add([]byte{0x5a, 0x00, 0xc2, 0x3e, 0x01, 0x07})

	kind := dsProtoKind(f)

	f.Fuzz(func(t *testing.T, raw []byte) {
		t.Helper()

		var doc descriptorpb.FileDescriptorProto

		if proto.Unmarshal(raw, &doc) != nil {
			return
		}

		tree, err := kind.Encode(&doc)
		if err != nil {
			assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "%v", err)

			return
		}

		back := dsDecode(t, kind, tree)
		assert.True(t, proto.Equal(&doc, back), "round trip changed the document")
		assert.Equal(t, tree.Root, dsEncode(t, kind, back).Root, "re-encode root")

		dsAssertGrowthIsLocal(t, kind, &doc, tree)
	})
}

// dsAssertGrowthIsLocal appends one message to doc and checks that every node of its
// tree survives and the root changes.
func dsAssertGrowthIsLocal(
	tb testing.TB,
	kind *docstore.Kind,
	doc *descriptorpb.FileDescriptorProto,
	tree docstore.Tree,
) {
	tb.Helper()

	grown, ok := proto.Clone(doc).(*descriptorpb.FileDescriptorProto)
	require.True(tb, ok)

	grown.MessageType = append(grown.MessageType, dsMessage("fuzz-extra", "f"))

	next := dsEncode(tb, kind, grown)

	assert.NotEqual(tb, tree.Root, next.Root)

	for hash := range tree.Bodies {
		if hash != tree.Root {
			assert.Contains(tb, next.Bodies, hash, "an existing node moved")
		}
	}
}

// dsChartSpecDoc renders the spec as the struct document the chartspec kind stores.
func dsChartSpecDoc(tb testing.TB, spec *types.ChartSpec) *structpb.Struct {
	tb.Helper()

	wire, err := spec.Wire()
	require.NoError(tb, err)

	doc := new(structpb.Struct)
	require.NoError(tb, doc.UnmarshalJSON(wire))

	return doc
}

// TestDocstore_ChartspecKindKeepsHashes tests ChartSpecKind.
//
// Why this test is important:
//   - ChartSpec documents already live in a store under the hashes foundation/chartspec
//     gave them; moving them under the docstore must not re-address a single node, or
//     every saved chart would look rewritten.
//
// What it tests:
//   - The root and every node body the kind encodes equal chartspec.Encode's.
//   - Decode returns a document equal to the one saved.
//   - A document that is not a struct, or not a ChartSpec, is CodeInvalidInput.
func TestDocstore_ChartspecKindKeepsHashes(t *testing.T) {
	t.Parallel()

	spec := decodeSpec(t, treeSpecJSON)
	want := encodeSpec(t, &spec)
	chartKind := docstore.ChartSpecKind()
	kind := &chartKind
	doc := dsChartSpecDoc(t, &spec)
	tree := dsEncode(t, kind, doc)

	assert.Equal(t, types.Hash(want.Root), tree.Root)
	assert.Len(t, tree.Bodies, len(want.Nodes))

	for hash, node := range want.Nodes {
		canonical, err := node.Canonical()
		require.NoError(t, err)
		assert.Equal(t, canonical, tree.Bodies[types.Hash(hash)])
	}

	assert.True(t, proto.Equal(doc, dsDecode(t, kind, tree)))

	_, err := kind.Encode(new(descriptorpb.FileDescriptorProto))
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "wrong type: %v", err)

	bad, err := structpb.NewStruct(map[string]any{"grain": []any{1.0}})
	require.NoError(t, err)

	_, err = kind.Encode(bad)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "wrong shape: %v", err)
}

// dsChain builds n commits over documents docs[i], oldest first, each the child of the
// one before, and returns their hashes and bodies with the nodes of every tree.
func dsChain(
	tb testing.TB,
	kind *docstore.Kind,
	docs ...proto.Message,
) (hashes []types.Hash, bodies map[types.Hash][]byte) {
	tb.Helper()

	bodies = map[types.Hash][]byte{}
	hashes = make([]types.Hash, 0, len(docs))

	var parents []types.Hash

	when := dsClock(tb, dsEpoch)

	for idx, doc := range docs {
		tree := dsEncode(tb, kind, doc)

		maps.Copy(bodies, tree.Bodies)

		commit := docstore.Commit{
			Root:    tree.Root,
			Parents: parents,
			Author:  "author",
			Message: "c" + string(rune('1'+idx)),
			At:      when.Add(time.Duration(idx) * time.Hour),
			Meta:    nil,
		}

		hash, body, err := docstore.EncodeCommit(&commit)
		require.NoError(tb, err)

		bodies[hash] = body
		hashes = append(hashes, hash)
		parents = []types.Hash{hash}
	}

	return hashes, bodies
}

// TestDocstore_CommitChainBreaksOnEdit tests commit/v1 and VerifyChain.
//
// Why this test is important:
//   - History is only evidence if an edit to an old commit is detectable from any later
//     one: each commit names its parent by hash, so tampering must break every chain
//     that runs through it.
//
// What it tests:
//   - EncodeCommit and DecodeCommit round-trip every field, in UTC.
//   - VerifyChain passes on an intact three-commit chain.
//   - Altering commit 1's body makes verification from commit 2 and from commit 3
//     fail with CodeInternal; verification from commit 1 itself fails too.
//   - A parent the getter lacks is CodeNotFound; an empty commit root is refused.
func TestDocstore_CommitChainBreaksOnEdit(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)
	hashes, bodies := dsChain(
		t,
		kind,
		dsFile(
			dsMessage(dsWidget),
		),
		dsFile(dsMessage(dsGadget)),
		dsFile(dsMessage(dsGizmo)),
	)
	ctx := context.Background()
	get := dsBodies(bodies)

	for _, head := range hashes {
		require.NoError(t, docstore.VerifyChain(ctx, head, get))
	}

	original := docstore.Commit{
		Root:    hashes[0],
		Parents: []types.Hash{hashes[1]},
		Author:  "a",
		Message: "m",
		At:      dsClock(t, dsOffsetTime),
		Meta:    map[string]string{textK: "v"},
	}
	_, body, err := docstore.EncodeCommit(&original)
	require.NoError(t, err)

	decoded, err := docstore.DecodeCommit(body)
	require.NoError(t, err)
	assert.Equal(t, original.Root, decoded.Root)
	assert.Equal(t, original.Parents, decoded.Parents)
	assert.Equal(t, original.Meta, decoded.Meta)
	assert.True(t, original.At.Equal(decoded.At))
	assert.Equal(t, time.UTC, decoded.At.Location())

	forged := maps.Clone(bodies)

	forged[hashes[0]] = append([]byte(`{"author":"mallory",`), bodies[hashes[0]][1:]...)

	tampered := dsBodies(forged)
	for _, head := range hashes {
		err = docstore.VerifyChain(ctx, head, tampered)
		assert.True(t, apperr.Is(err, apperr.CodeInternal), "from %s: %v", head, err)
	}

	delete(forged, hashes[0])
	delete(forged, hashes[1])

	err = docstore.VerifyChain(ctx, hashes[2], dsBodies(forged))
	assert.True(t, apperr.Is(err, apperr.CodeNotFound), "missing parent: %v", err)

	_, _, err = docstore.EncodeCommit(&docstore.Commit{
		Root: types.Hash{}, Parents: nil, Author: "", Message: "",
		At: time.Time{}, Meta: nil,
	})
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "zero root: %v", err)
}

// dsMocks returns the mock stores of one test.
func dsMocks(tb testing.TB) (*mocks.MockNodeStore, *mocks.MockRefStore) {
	tb.Helper()

	ctrl := gomock.NewController(tb)

	return mocks.NewMockNodeStore(ctrl), mocks.NewMockRefStore(ctrl)
}

// dsServe makes nodes answer Get from bodies, under dsScope only.
func dsServe(nodes *mocks.MockNodeStore, bodies map[types.Hash][]byte) {
	nodes.EXPECT().Get(gomock.Any(), gomock.Any()).DoAndReturn(
		func(_ context.Context, key types.NodeKey) (types.Node, error) {
			body, ok := bodies[key.Hash]
			if !ok || key.Scope != dsScope {
				return types.Node{}, apperr.New(apperr.CodeNotFound, "no node")
			}

			return types.Node{Body: body, Key: key}, nil
		},
	).AnyTimes()
}

// TestDocstore_SaveMovesDraftFromParent tests Store.Save and Store.Get.
//
// Why this test is important:
//   - A save is only safe if its nodes and commit are stored before the draft moves,
//     and the draft moves only from the version the editor started from; otherwise a
//     head could name a commit that is not there, or one editor could overwrite another.
//
// What it tests:
//   - Every put node is stored under the save's scope at the hash of its body, the
//     commit among them, naming the document's root and the parent.
//   - The draft ref is moved from the parent to the returned commit hash.
func TestDocstore_SaveMovesDraftFromParent(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)
	nodes, refs := dsMocks(t)
	store := docstore.New(nodes, refs, dsRegistry(t, kind))
	parent := types.Hash{dsParentSeed}
	when := dsClock(t, dsEpoch).Add(time.Hour)

	var (
		put  []types.Node
		move types.RefMove
	)

	nodes.EXPECT().Put(gomock.Any(), gomock.Any()).DoAndReturn(
		func(_ context.Context, node types.Node) (types.PutResult, error) {
			put = append(put, node)

			return types.PutResult{Stored: true, Conflict: false}, nil
		},
	).AnyTimes()
	refs.EXPECT().Move(gomock.Any(), gomock.Any()).DoAndReturn(
		func(_ context.Context, m *types.RefMove) (bool, error) {
			move = *m

			return true, nil
		},
	)

	doc := dsFile(dsMessage(dsWidget, textID))
	head, err := store.Save(context.Background(), &docstore.SaveRequest{
		Scope: dsScope, Kind: dsKindName, Doc: doc, Parent: parent,
		Author: "ada", Message: "first", At: when, Meta: map[string]string{textK: "v"},
		Facts: nil,
	})
	require.NoError(t, err)

	assert.Equal(t, types.RefKey{Scope: dsScope, Name: docstore.RefDraft}, move.Key)
	assert.Equal(t, parent, move.From)
	assert.Equal(t, head, move.To)

	byHash := map[types.Hash][]byte{}

	for _, node := range put {
		assert.Equal(t, dsScope, node.Key.Scope)

		byHash[node.Key.Hash] = node.Body
	}

	commit, err := docstore.DecodeCommit(byHash[head])
	require.NoError(t, err)
	assert.Equal(t, cas.Sum("commit/v1", byHash[head]), head)
	assert.Equal(t, []types.Hash{parent}, commit.Parents)
	assert.Equal(t, "ada", commit.Author)
	assert.Equal(t, dsEncode(t, kind, doc).Root, commit.Root)
}

// TestDocstore_SaveRefusesBadRequests tests Store.Save's refusals.
//
// Why this test is important:
//   - A save that names a kind nobody registered, or carries a document of another
//     type, must fail before anything is stored: a half-written version is a commit
//     nobody can read.
//
// What it tests:
//   - An unknown kind is CodeNotFound and a document the kind refuses is
//     CodeInvalidInput; the mock stores expect no call, so any write fails the test.
func TestDocstore_SaveRefusesBadRequests(t *testing.T) {
	t.Parallel()

	nodes, refs := dsMocks(t)
	store := docstore.New(nodes, refs, dsRegistry(t, dsProtoKind(t)))
	when := dsClock(t, dsEpoch)

	_, err := store.Save(context.Background(), &docstore.SaveRequest{
		Scope: dsScope, Kind: textNope, Doc: dsFile(), Parent: types.Hash{},
		Author: "", Message: "", At: when, Meta: nil, Facts: nil,
	})
	assert.True(t, apperr.Is(err, apperr.CodeNotFound), "unknown kind: %v", err)

	_, err = store.Save(context.Background(), &docstore.SaveRequest{
		Scope: dsScope, Kind: dsKindName, Doc: new(structpb.Struct),
		Parent: types.Hash{}, Author: "", Message: "", At: when, Meta: nil, Facts: nil,
	})
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "wrong doc: %v", err)
}

// TestDocstore_GetReadsASavedVersion tests Store.Get and Store.Head.
//
// Why this test is important:
//   - Reading back a version is the other half of the save contract: the commit must
//     verify against its address and the document must decode from the same scope.
//
// What it tests:
//   - Get returns the document and the commit for a commit hash.
//   - Head returns the hash a ref names.
//   - A commit whose stored body does not hash to its address is CodeInternal.
func TestDocstore_GetReadsASavedVersion(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)
	nodes, refs := dsMocks(t)
	store := docstore.New(nodes, refs, dsRegistry(t, kind))
	doc := dsRichFile()
	hashes, bodies := dsChain(t, kind, doc)

	dsServe(nodes, bodies)

	got, commit, err := store.Get(context.Background(), dsScope, dsKindName, hashes[0])
	require.NoError(t, err)
	assert.True(t, proto.Equal(doc, got))
	assert.Equal(t, "c1", commit.Message)

	refs.EXPECT().Ref(gomock.Any(), types.RefKey{Scope: dsScope, Name: textX}).
		Return(hashes[0], nil)

	head, err := store.Head(context.Background(), dsScope, textX)
	require.NoError(t, err)
	assert.Equal(t, hashes[0], head)

	bodies[hashes[0]] = []byte(`{"root":"00"}`)

	_, _, err = store.Get(context.Background(), dsScope, dsKindName, hashes[0])
	assert.True(t, apperr.Is(err, apperr.CodeInternal), "forged commit: %v", err)
}

// TestDocstore_LostRaceReturnsHead tests the compare-and-swap on the draft.
//
// Why this test is important:
//   - Two editors saving from the same version must produce one winner and one clear
//     conflict; the loser needs the winner's head in the error to rebase and retry
//     without a second round trip.
//
// What it tests:
//   - When the ref store refuses the move, Save returns CodeConflict whose details
//     carry the current head under DetailHead, and no hash.
//   - When the ref has vanished too, the conflict carries an empty head.
//   - A ref store failure is returned as it is.
func TestDocstore_LostRaceReturnsHead(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)
	nodes, refs := dsMocks(t)
	store := docstore.New(nodes, refs, dsRegistry(t, kind))
	winner := types.Hash{dsWinnerSeed}
	draft := types.RefKey{Scope: dsScope, Name: docstore.RefDraft}
	req := docstore.SaveRequest{
		Scope: dsScope,
		Kind:  dsKindName,
		Doc:   dsFile(dsMessage(dsWidget)),
		Parent: types.Hash{
			dsParentSeed,
		},
		Author:  "",
		Message: "",
		At:      time.Time{},
		Meta:    nil,
		Facts:   nil,
	}

	nodes.EXPECT().Put(gomock.Any(), gomock.Any()).
		Return(types.PutResult{Stored: true, Conflict: false}, nil).AnyTimes()
	refs.EXPECT().Move(gomock.Any(), gomock.Any()).Return(false, nil).Times(dsRepeats)
	refs.EXPECT().Ref(gomock.Any(), draft).Return(winner, nil)
	refs.EXPECT().Ref(gomock.Any(), draft).
		Return(types.Hash{}, apperr.New(apperr.CodeNotFound, "gone"))
	refs.EXPECT().Ref(gomock.Any(), draft).
		Return(types.Hash{}, apperr.New(apperr.CodeUnavailable, "down"))

	head, err := store.Save(context.Background(), &req)
	assert.Equal(t, types.Hash{}, head)
	require.True(t, apperr.Is(err, apperr.CodeConflict), "%v", err)

	var appErr *apperr.AppError

	require.ErrorAs(t, err, &appErr)
	assert.Equal(t, winner.String(), appErr.Details[docstore.DetailHead])

	_, err = store.Save(context.Background(), &req)
	require.ErrorAs(t, err, &appErr)
	assert.Empty(t, appErr.Details[docstore.DetailHead])
	assert.True(t, apperr.Is(err, apperr.CodeConflict))

	_, err = store.Save(context.Background(), &req)
	assert.True(t, apperr.Is(err, apperr.CodeUnavailable), "%v", err)
}

// TestDocstore_PublishedRefusesNonDescendant tests the forward-only Publish.
//
// Why this test is important:
//   - A published ref is what readers trust; moving it sideways or backwards would
//     silently retract or fork what was released, so only a descendant may take it.
//
// What it tests:
//   - Publishing a sibling or an older ancestor is CodeFailedPrecondition, an unknown
//     commit is CodeNotFound, and no ref is moved (the RefStore mock expects no Move).
//   - Republishing the commit the ref already names is a no-op.
//   - The draft ref and an undeclared ref are CodeInvalidInput.
//
// The forward move, creating a ref, a kind's own ref and the lost race are
// TestDocstore_PublishToDeclaredRefs's.
func TestDocstore_PublishedRefusesNonDescendant(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)

	kind.Refs = []string{textStaging}

	nodes, refs := dsMocks(t)
	store := docstore.New(nodes, refs, dsRegistry(t, kind))
	hashes, bodies := dsChain(
		t,
		kind,
		dsFile(
			dsMessage(dsWidget),
		),
		dsFile(dsMessage(dsGadget)),
		dsFile(dsMessage(dsGizmo)),
	)
	sibling, siblingBodies := dsChain(
		t,
		kind,
		dsFile(
			dsMessage(dsWidget),
		),
		dsFile(dsMessage(dsGadget)),
		dsFile(dsMessage(dsAdded)),
	)
	ctx := context.Background()

	maps.Copy(bodies, siblingBodies)

	dsServe(nodes, bodies)

	published := types.RefKey{Scope: dsScope, Name: docstore.RefPublished}
	refs.EXPECT().Ref(gomock.Any(), published).Return(hashes[2], nil).Times(dsRepeats)

	err := store.Publish(ctx, dsScope, dsKindName, docstore.RefPublished, sibling[2])
	assert.True(t, apperr.Is(err, apperr.CodeFailedPrecondition), "sibling: %v", err)

	err = store.Publish(ctx, dsScope, dsKindName, docstore.RefPublished, hashes[0])
	assert.True(t, apperr.Is(err, apperr.CodeFailedPrecondition), "ancestor: %v", err)

	require.NoError(t, store.Publish(ctx, dsScope, dsKindName,
		docstore.RefPublished, hashes[2]), "the commit the ref names is a no-op")

	err = store.Publish(
		ctx,
		dsScope,
		dsKindName,
		docstore.RefPublished,
		types.Hash{dsUnknownSeed},
	)
	assert.True(t, apperr.Is(err, apperr.CodeNotFound), "unknown: %v", err)

	for _, ref := range []string{docstore.RefDraft, textNope} {
		err = store.Publish(ctx, dsScope, dsKindName, ref, hashes[2])
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), dsFailFormat, ref, err)
	}
}

// TestDocstore_PublishToDeclaredRefs tests Publish on a ref a kind declares.
//
// Why this test is important:
//   - A kind may release through its own refs (a staging ref beside published); they
//     must follow the same forward-only rule, create on first use, and settle a race
//     with a conflict that names the head.
//
// What it tests:
//   - A declared ref that names an ancestor moves to the descendant, from the ancestor.
//   - A declared ref that does not exist is created from the zero hash, and losing that
//     race is CodeConflict.
func TestDocstore_PublishToDeclaredRefs(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)

	kind.Refs = []string{textStaging}

	nodes, refs := dsMocks(t)
	store := docstore.New(nodes, refs, dsRegistry(t, kind))
	hashes, bodies := dsChain(
		t,
		kind,
		dsFile(
			dsMessage(dsWidget),
		),
		dsFile(dsMessage(dsGadget)),
		dsFile(dsMessage(dsGizmo)),
	)
	ctx := context.Background()

	dsServe(nodes, bodies)

	staging := types.RefKey{Scope: dsScope, Name: textStaging}
	refs.EXPECT().Ref(gomock.Any(), staging).Return(hashes[0], nil)
	refs.EXPECT().Move(gomock.Any(), &types.RefMove{
		Key: staging, From: hashes[0], To: hashes[2],
	}).Return(true, nil)

	require.NoError(t, store.Publish(ctx, dsScope, dsKindName, textStaging, hashes[2]),
		"a descendant moves the ref")

	refs.EXPECT().Ref(gomock.Any(), staging).
		Return(types.Hash{}, apperr.New(apperr.CodeNotFound, "none"))
	refs.EXPECT().Move(gomock.Any(), &types.RefMove{
		Key: staging, From: types.Hash{}, To: hashes[0],
	}).Return(false, nil)
	refs.EXPECT().Ref(gomock.Any(), staging).Return(hashes[2], nil)

	err := store.Publish(ctx, dsScope, dsKindName, textStaging, hashes[0])
	assert.True(t, apperr.Is(err, apperr.CodeConflict), "lost race: %v", err)
}

// dsCountingGetter wraps get so a test sees how many calls were made and which
// hashes were asked for.
func dsCountingGetter(
	get docstore.Getter,
) (counting docstore.Getter, calls *int, asked map[types.Hash]bool) {
	calls = new(int)
	asked = map[types.Hash]bool{}

	counting = func(
		ctx context.Context,
		hashes []types.Hash,
	) (map[types.Hash][]byte, error) {
		*calls++

		for _, hash := range hashes {
			asked[hash] = true
		}

		return get(ctx, hashes)
	}

	return counting, calls, asked
}

// TestDocstore_DiffDescendsOnlyWhereHashesDiffer tests the generic Diff.
//
// Why this test is important:
//   - Comparing two versions of a 10,000-case set must cost what changed, not the size
//     of the set: an unchanged case must never be fetched, and the reads of a level
//     must go out together, not one case per round trip.
//
// What it tests:
//   - Changes name keyed paths: a changed field list reads
//     message_type[name=Widget].field, an added and a removed message read
//     message_type[name=Added] and message_type[name=Gone], each with its hashes.
//   - No hash shared by both trees is ever requested, and the reads take two calls
//     however many messages the list holds.
//   - Equal roots and a zero side return without any fetch.
//   - A reorder alone is one change at the list path.
func TestDocstore_DiffDescendsOnlyWhereHashesDiffer(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)
	messages := dsStableFixture()
	before := dsEncode(t, kind, dsFile(messages...))
	after := append(
		[]*descriptorpb.DescriptorProto{
			dsMessage(dsWidget, textID, dsExtraField),
			dsMessage(dsAdded),
		},
		messages[2:]...,
	)
	next := dsEncode(t, kind, dsFile(after...))

	get, calls, asked := dsCountingGetter(
		dsBodies(mergeBodies(before.Bodies, next.Bodies)),
	)

	changes, err := docstore.Diff(context.Background(), kind, before.Root, next.Root, get)
	require.NoError(t, err)

	paths := make([]string, 0, len(changes))
	for _, change := range changes {
		paths = append(paths, change.Path)
	}

	assert.Equal(t, []string{
		dsMessageList + "[name=" + dsAdded + "]",
		dsMessageList + "[name=" + dsGone + "]",
		dsMessageList + "[name=" + dsWidget + "].field",
	}, paths)
	assert.True(t, changes[0].Before.IsZero() && !changes[0].After.IsZero())
	assert.True(t, !changes[1].Before.IsZero() && changes[1].After.IsZero())

	for hash := range before.Bodies {
		if _, shared := next.Bodies[hash]; shared {
			assert.False(t, asked[hash], "an unchanged node was fetched")
		}
	}

	assert.LessOrEqual(t, *calls, dsMaxReads, "reads are batched per level")
}

// dsStableFixture returns a removed message, a message the diff tests edit and many
// that never change.
func dsStableFixture() []*descriptorpb.DescriptorProto {
	messages := make([]*descriptorpb.DescriptorProto, 0, dsStableMessages+dsPathNodes)

	messages = append(messages, dsMessage(dsGone, textID), dsMessage(dsWidget, textID))

	for idx := range dsStableMessages {
		name := "Stable" + string(
			rune('A'+idx%dsLetters),
		) + string(
			rune('a'+idx/dsLetters),
		)

		messages = append(messages, dsMessage(name, textID))
	}

	return messages
}

// TestDocstore_DiffShortCircuits tests the cases Diff answers without reading.
//
// Why this test is important:
//   - A diff of a version against itself, or against nothing, is the common first call
//     of a history view; it must cost no read, and a reorder must not read as edits.
//
// What it tests:
//   - Equal roots are no change and a zero side is one root change, both with no
//     Getter call.
//   - A keyed list that only changed order is one change at the list path.
func TestDocstore_DiffShortCircuits(t *testing.T) {
	t.Parallel()

	kind := dsProtoKind(t)
	ctx := context.Background()
	messages := dsStableFixture()[:dsMessageCount]
	small := dsEncode(t, kind, dsFile(messages...))
	next := dsEncode(t, kind, dsFile(messages[1], messages[0], messages[2]))

	idle, idleCalls, _ := dsCountingGetter(dsBodies(nil))

	same, err := docstore.Diff(ctx, kind, small.Root, small.Root, idle)
	require.NoError(t, err)
	assert.Empty(t, same)

	whole, err := docstore.Diff(ctx, kind, types.Hash{}, next.Root, idle)
	require.NoError(t, err)
	assert.Equal(t, []docstore.Change{{Path: "", Before: types.Hash{}, After: next.Root}},
		whole)
	assert.Zero(t, *idleCalls)

	moved, err := docstore.Diff(ctx, kind, small.Root, next.Root,
		dsBodies(mergeBodies(small.Bodies, next.Bodies)))
	require.NoError(t, err)
	require.Len(t, moved, 1)
	assert.Equal(t, dsMessageList, moved[0].Path)
}

// mergeBodies returns one map holding every body of left and right.
func mergeBodies(left, right map[types.Hash][]byte) map[types.Hash][]byte {
	out := make(map[types.Hash][]byte, len(left)+len(right))

	maps.Copy(out, left)
	maps.Copy(out, right)

	return out
}

// dsHistoryFixture returns a store over a four-commit history, oldest first: the Widget
// message arrives in c1, gains a field in c3; the Gadget message arrives in c2 and gains
// a field in c4.
func dsHistoryFixture(t *testing.T) (*docstore.Store, []types.Hash) {
	t.Helper()

	kind := dsProtoKind(t)
	nodes, refs := dsMocks(t)
	hashes, bodies := dsChain(
		t,
		kind,
		dsFile(dsMessage(dsWidget, textID)),
		dsFile(dsMessage(dsWidget, textID), dsMessage(dsGadget, textID)),
		dsFile(dsMessage(dsWidget, textID, textLabel), dsMessage(dsGadget, textID)),
		dsFile(
			dsMessage(dsWidget, textID, textLabel),
			dsMessage(dsGadget, textID, textX),
		),
	)

	dsServe(nodes, bodies)

	return docstore.New(nodes, refs, dsRegistry(t, kind)), hashes
}

// TestDocstore_HistoryPagesNewestFirst tests Store.History.
//
// Why this test is important:
//   - A history view pages through a long chain; a page that repeated or skipped a
//     commit at the boundary, or never reported the end, would loop or lose versions.
//
// What it tests:
//   - Pages come newest first along first parents, each cursor resumes at the next
//     commit, and the last page ends with the zero cursor.
func TestDocstore_HistoryPagesNewestFirst(t *testing.T) {
	t.Parallel()

	store, hashes := dsHistoryFixture(t)
	ctx := context.Background()

	first, cursor, err := store.History(ctx, dsScope, hashes[3], docstore.Page{
		After: types.Hash{}, Limit: dsPageSize,
	})
	require.NoError(t, err)
	assert.Equal(t, []string{"c4", "c3", "c2"}, dsMessages(first))
	assert.Equal(t, hashes[1], cursor)

	rest, cursor, err := store.History(ctx, dsScope, hashes[3], docstore.Page{
		After: cursor, Limit: dsPageSize,
	})
	require.NoError(t, err)
	assert.Equal(t, []string{"c1"}, dsMessages(rest))
	assert.True(t, cursor.IsZero())
}

// TestDocstore_PathHistoryListsOnlyChangingCommits tests History and PathHistory.
//
// Why this test is important:
//   - "Who changed this case, and when" is the question a version history exists to
//     answer; listing every commit, or paging past the end, would bury the answer.
//
// What it tests:
//   - PathHistory lists only the commits where the path's hash changed, newest first,
//     in pages, including the commit that introduced the path, and stops where the
//     path is absent; a full page whose walk reached the root carries the zero cursor.
//   - A path the head lacks lists nothing; a malformed path is CodeInvalidInput.
func TestDocstore_PathHistoryListsOnlyChangingCommits(t *testing.T) {
	t.Parallel()

	store, hashes := dsHistoryFixture(t)
	ctx := context.Background()

	widget := dsMessageList + "[name=" + dsWidget + "]"

	page, cursor, err := store.PathHistory(ctx, dsScope, dsKindName, hashes[3], widget,
		docstore.Page{After: types.Hash{}, Limit: 1})
	require.NoError(t, err)
	assert.Equal(t, []string{"c3"}, dsMessages(page))
	assert.Equal(t, hashes[2], cursor)

	page, cursor, err = store.PathHistory(ctx, dsScope, dsKindName, hashes[3], widget,
		docstore.Page{After: cursor, Limit: dsWidePage})
	require.NoError(t, err)
	assert.Equal(t, []string{"c1"}, dsMessages(page))
	assert.True(t, cursor.IsZero())

	page, cursor, err = store.PathHistory(ctx, dsScope, dsKindName, hashes[3], widget,
		docstore.Page{After: types.Hash{}, Limit: 2})
	require.NoError(t, err)
	assert.Equal(t, []string{"c3", "c1"}, dsMessages(page))
	assert.True(t, cursor.IsZero(), "a full page that reached the root ends the walk")

	page, _, err = store.PathHistory(
		ctx,
		dsScope,
		dsKindName,
		hashes[3],
		dsMessageList+"[name="+dsGadget+"].field",
		docstore.Page{After: types.Hash{}, Limit: 0},
	)
	require.NoError(t, err)
	assert.Equal(t, []string{"c4", "c2"}, dsMessages(page), "stops where it is absent")

	page, cursor, err = store.PathHistory(
		ctx,
		dsScope,
		dsKindName,
		hashes[0],
		dsMessageList+"[name="+dsGadget+"]",
		docstore.Page{After: types.Hash{}, Limit: dsWidePage},
	)
	require.NoError(t, err)
	assert.Empty(t, page)
	assert.True(t, cursor.IsZero())

	for _, bad := range []string{"a[", ".a", "a.", "a[x=y", "a[b]c"} {
		_, _, err = store.PathHistory(ctx, dsScope, dsKindName, hashes[3], bad,
			docstore.Page{After: types.Hash{}, Limit: 1})
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "%q: %v", bad, err)
	}
}

// dsMessages lists the messages of commits.
func dsMessages(commits []docstore.Commit) []string {
	out := make([]string, 0, len(commits))
	for _, commit := range commits {
		out = append(out, commit.Message)
	}

	return out
}
