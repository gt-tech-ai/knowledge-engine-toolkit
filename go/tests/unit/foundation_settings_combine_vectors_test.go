package unit_test

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/protobuf/encoding/protojson"
	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/settings"
)

// combineEntry is one entry of a shared combine case.
type combineEntry struct {
	// Node is "kind:id".
	Node string `json:"node"`
	// Resource qualifies the value.
	Resource string `json:"resource"`
	// Value is the entry's JSON value; absent is a nil value and null a structpb null,
	// both no value.
	Value json.RawMessage `json:"value"`
	// Locked marks a lock.
	Locked bool `json:"locked"`
}

// combineExpect is a shared case's expected fold.
type combineExpect struct {
	// Value is the folded JSON value; null is no value.
	Value json.RawMessage `json:"value"`
	// Binding are the indexes of the binding entries.
	Binding []int `json:"binding"`
	// Error is set when Combine must refuse the case with CodeInvalidInput.
	Error bool `json:"error"`

	// Universe is the expected universe flag.
	Universe bool `json:"universe"`
}

// combineVector is one shared combine case of testdata/settings/combine_vectors.json.
type combineVector struct {
	// Name labels the case.
	Name string `json:"name"`
	// Op, Order and ResourceKind describe the key.
	Op           string `json:"op"`
	Order        string `json:"order"`
	ResourceKind string `json:"resource_kind"`
	// Codec names the value codec; Ranks order an enum.
	Codec string   `json:"codec"`
	Ranks []string `json:"ranks"`
	// Entries are the entries folded, root first.
	Entries []combineEntry `json:"entries"`
	// Floor is the value a floored fold starts from; absent folds with Combine.
	Floor json.RawMessage `json:"floor"`
	// Roots are the scope roots ("kind:id") whose value turns the floor off.
	Roots []string `json:"roots"`
	// Expect is the expected fold.
	Expect combineExpect `json:"expect"`

	// Lockable marks a key whose locked entries count as locks.
	Lockable bool `json:"lockable"`
}

// vectorBoolCodec names the Bool codec in a shared case.
const vectorBoolCodec = "bool"

// combineCodec builds the codec a case names.
func combineCodec(tb testing.TB, vector *combineVector) *types.SettingsCodec {
	tb.Helper()

	const bound = 1 << 20

	switch vector.Codec {
	case "integer":
		return settings.Integer(-bound, bound, 0)
	case "number":
		return settings.Number(-bound, bound, 0)
	case vectorBoolCodec:
		return settings.Bool(false)
	case "enum":
		return settings.Enum(vector.Ranks[0], vector.Ranks...)
	case "text":
		return settings.Text("")
	case "string_set":
		return settings.StringSet()
	case "integer_set":
		return settings.IntegerSet(-bound, bound)
	case "optional_bool":
		return settings.OptionalBool()
	}

	tb.Fatalf("unknown codec %q", vector.Codec)

	return nil
}

// combineValue decodes a JSON value; absent or null is nil.
func combineValue(tb testing.TB, raw json.RawMessage) *structpb.Value {
	tb.Helper()

	if len(raw) == 0 || string(raw) == "null" {
		return nil
	}

	var value structpb.Value

	require.NoError(tb, protojson.Unmarshal(raw, &value))

	return &value
}

// entryValue decodes an entry's JSON value: absent is nil, and null a structpb null,
// so a case folds both kinds of no value.
func entryValue(tb testing.TB, raw json.RawMessage) *structpb.Value {
	tb.Helper()

	if len(raw) == 0 {
		return nil
	}

	var value structpb.Value

	require.NoError(tb, protojson.Unmarshal(raw, &value))

	return &value
}

// vectorNode parses a "kind:id" node of a shared case.
func vectorNode(tb testing.TB, raw string) types.SettingsNode {
	tb.Helper()

	kind, id, ok := strings.Cut(raw, ":")
	require.True(tb, ok, raw)

	return types.SettingsNode{Kind: types.SettingsNodeKind(kind), ID: id}
}

// foldVector folds a case: with CombineFloored when it names a floor, else Combine.
func foldVector(
	tb testing.TB, spec *types.SettingsSpec, vector *combineVector,
) (settings.Combined, error) {
	tb.Helper()

	entries := combineEntries(tb, vector)
	if len(vector.Floor) == 0 {
		return settings.Combine(spec, entries)
	}

	roots := make([]types.SettingsNode, 0, len(vector.Roots))
	for _, root := range vector.Roots {
		roots = append(roots, vectorNode(tb, root))
	}

	return settings.CombineFloored(
		spec, entries, settings.Floor{Value: entryValue(tb, vector.Floor), Roots: roots},
	)
}

// combineEntries turns a case's entries into settings entries.
func combineEntries(tb testing.TB, vector *combineVector) []types.SettingsEntry {
	tb.Helper()

	out := make([]types.SettingsEntry, len(vector.Entries))

	for i, entry := range vector.Entries {
		out[i] = types.SettingsEntry{
			Value:    entryValue(tb, entry.Value),
			Node:     vectorNode(tb, entry.Node),
			Resource: entry.Resource,
			Commit:   "",
			Locked:   entry.Locked,
		}
	}

	return out
}

// TestSettings_CombineMatchesSharedVectors tests Combine against every shared case.
//
// Why this test is important:
//   - The Python combine half and the token ledger's ceiling fold read the same file;
//     one vector set keeps the languages from folding the same values differently.
//
// What it tests:
//   - For each case of testdata/settings/combine_vectors.json, Combine (CombineFloored
//     for a case that names a floor and its scope roots) returns the expected value
//     (null for no value), universe flag and binding indexes, or, for a case that
//     expects an error, refuses it with CodeInvalidInput.
func TestSettings_CombineMatchesSharedVectors(t *testing.T) {
	t.Parallel()

	raw, err := os.ReadFile(
		filepath.Join(
			textDotDot,
			textDotDot,
			textDotDot,
			"testdata",
			"settings",
			"combine_vectors.json",
		),
	)
	require.NoError(t, err)

	var vectors []combineVector

	require.NoError(t, json.Unmarshal(raw, &vectors))
	require.NotEmpty(t, vectors)

	for i := range vectors {
		vector := &vectors[i]
		spec := stSpec("k.vector", types.SettingsConstraint, combineCodec(t, vector))

		spec.Op = types.SettingsOperator(vector.Op)
		spec.Order = types.SettingsOrder(vector.Order)
		spec.ResourceKind = vector.ResourceKind
		spec.Lockable = vector.Lockable

		got, err := foldVector(t, &spec, vector)
		if vector.Expect.Error {
			assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), vector.Name)

			continue
		}

		require.NoError(t, err, vector.Name)

		want := combineValue(t, vector.Expect.Value)
		if want == nil {
			assert.Nil(t, got.Value, vector.Name)
		} else if assert.NotNil(t, got.Value, vector.Name) {
			assert.Equal(t, want.AsInterface(), got.Value.AsInterface(), vector.Name)
		}

		assert.Equal(t, vector.Expect.Universe, got.Universe, vector.Name)
		assert.Equal(
			t,
			append([]int{}, vector.Expect.Binding...),
			append([]int{}, got.Binding...),
			vector.Name,
		)
	}
}
