package unit_test

import (
	"math"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/settings"
)

const (
	// stPlaces and stPeople name the two fixture axes.
	stPlaces = "places"
	stPeople = "people"
	// stRoot, stSpace, stGroup and stMember are the fixture node kinds: root is shared,
	// space is on places, group (constraint-only) and member are on people.
	stRoot   types.SettingsNodeKind = "root"
	stSpace  types.SettingsNodeKind = "space"
	stGroup  types.SettingsNodeKind = "group"
	stMember types.SettingsNodeKind = "member"
	// stLimit is a lockable integer default on places.
	stLimit = "k.limit"
	// stCeiling is a tighten-only strictest constraint (lower binds) on root, space and
	// group, defaulting to stLimitDefault.
	stCeiling = "k.ceiling"
	// stList is a union constraint over string sets.
	stList = "k.list"
	// stAllowed is a resource-qualified, lockable, tighten-only intersection.
	stAllowed = "k.allowed"
	// stRegion is a tighten-only strictest constraint with the ancestor order.
	stRegion = "k.region"
	// stFlag is a tighten-only all constraint over booleans.
	stFlag = "k.flag"
	// stNote is a text default on people.
	stNote = "k.note"
	// stDenied is a resource-qualified union.
	stDenied = "k.denied"
	// stOptional is a default on places over a boolean that may be unset.
	stOptional = "k.optional"
	// stNumberSet is a union constraint over whole-number sets.
	stNumberSet = "k.numbers"
	// stLabel is a lockable, resource-qualified text default on places.
	stLabel = "k.label"
	// stWriter is the role that admits its holders at a space.
	stWriter = "writer"
	// stResourceKind is the resource kind of stAllowed, stDenied and stLabel.
	stResourceKind = "item"
	// stLimitMax and stLimitDefault bound and default stLimit.
	stLimitMax     = 100
	stLimitDefault = 10
)

// stAxes builds the two fixture axes: places root→space, people root→group→member with
// group constraint-only.
func stAxes() []types.SettingsAxis {
	return []types.SettingsAxis{
		{
			Name:           stPlaces,
			Path:           []types.SettingsNodeKind{stRoot, stSpace},
			ConstraintOnly: nil,
		},
		{
			Name:           stPeople,
			Path:           []types.SettingsNodeKind{stRoot, stGroup, stMember},
			ConstraintOnly: []types.SettingsNodeKind{stGroup},
		},
	}
}

// stSpec returns a spec with every field set to its zero value but the ones given.
func stSpec(
	name string,
	kind types.SettingsKeyKind,
	codec *types.SettingsCodec,
) types.SettingsSpec {
	return types.SettingsSpec{
		MinRoles: nil, Codec: codec, Name: name, Kind: kind, Axis: "", Op: "", Order: "",
		ResourceKind: "", Nodes: nil, Lockable: false, TightenOnly: false,
	}
}

// stSpecs builds the valid fixture key set.
func stSpecs() []types.SettingsSpec {
	limit := stSpec(
		stLimit,
		types.SettingsDefault,
		settings.Integer(0, stLimitMax, stLimitDefault),
	)

	limit.Axis, limit.Lockable = stPlaces, true
	limit.MinRoles = map[types.SettingsNodeKind]types.SettingsRole{
		stSpace: {Name: stWriter, AdmitsHolder: true},
	}

	ceiling := stSpec(
		stCeiling,
		types.SettingsConstraint,
		settings.Integer(0, stLimitMax, stLimitDefault),
	)

	ceiling.Op, ceiling.Order = types.SettingsStrictest, types.SettingsOrderLower
	ceiling.TightenOnly = true
	ceiling.Nodes = []types.SettingsNodeKind{stRoot, stSpace, stGroup}

	list := stSpec(stList, types.SettingsConstraint, settings.StringSet())

	list.Op, list.Nodes = types.SettingsUnion, []types.SettingsNodeKind{
		stRoot,
		stSpace,
		stMember,
	}

	allowed := stSpec(stAllowed, types.SettingsConstraint, settings.Bool(true))

	allowed.Op, allowed.ResourceKind = types.SettingsIntersection, stResourceKind
	allowed.Lockable, allowed.TightenOnly = true, true
	allowed.Nodes = []types.SettingsNodeKind{stRoot, stSpace, stGroup, stMember}

	region := stSpec(stRegion, types.SettingsConstraint, settings.Text(""))

	region.Op, region.Order = types.SettingsStrictest, types.SettingsOrderAncestor
	region.TightenOnly, region.Nodes = true, []types.SettingsNodeKind{stRoot, stSpace}

	flag := stSpec(stFlag, types.SettingsConstraint, settings.Bool(true))

	flag.Op, flag.TightenOnly = types.SettingsAll, true
	flag.Nodes = []types.SettingsNodeKind{
		stRoot,
		stSpace,
		stGroup,
	}

	note := stSpec(stNote, types.SettingsDefault, settings.Text(""))

	note.Axis = stPeople

	return append(
		[]types.SettingsSpec{limit, ceiling, list, allowed, region, flag, note},
		stMoreSpecs()...,
	)
}

// stMoreSpecs builds the rest of the fixture keys: a resource-qualified union, a
// default over a boolean that may be unset, a union over sets of whole numbers and a
// lockable resource-qualified default.
func stMoreSpecs() []types.SettingsSpec {
	denied := stSpec(stDenied, types.SettingsConstraint, settings.Bool(false))

	denied.Op, denied.ResourceKind = types.SettingsUnion, stResourceKind
	denied.Nodes = []types.SettingsNodeKind{stRoot, stSpace}

	optional := stSpec(stOptional, types.SettingsDefault, settings.OptionalBool())

	optional.Axis = stPlaces

	numbers := stSpec(
		stNumberSet, types.SettingsConstraint, settings.IntegerSet(stSetMin, stSetMax),
	)

	numbers.Op, numbers.Nodes = types.SettingsUnion, []types.SettingsNodeKind{
		stRoot,
		stSpace,
		stMember,
	}

	label := stSpec(stLabel, types.SettingsDefault, settings.Text(""))

	label.Axis, label.ResourceKind, label.Lockable = stPlaces, stResourceKind, true

	return []types.SettingsSpec{denied, optional, numbers, label}
}

// stRegistry builds the fixture registry, failing the test on a refusal.
func stRegistry(tb testing.TB) *settings.Registry {
	tb.Helper()

	reg, err := settings.NewRegistry(stAxes(), stSpecs())
	require.NoError(tb, err)

	return reg
}

// stBreak returns the valid key set with the key named name changed by edit.
func stBreak(name string, edit func(*types.SettingsSpec)) []types.SettingsSpec {
	specs := stSpecs()

	for at := range specs {
		if specs[at].Name == name {
			edit(&specs[at])
		}
	}

	return specs
}

// stBroken is a broken copy of the valid set and the key its refusal must name.
type stBroken struct {
	key   string
	specs []types.SettingsSpec
}

// stBroke is the valid set with the key named name changed by edit, expecting a
// refusal naming that key.
func stBroke(name string, edit func(*types.SettingsSpec)) stBroken {
	return stBroken{key: name, specs: stBreak(name, edit)}
}

// stBrokenAxes are fixture axes that break a rule, by the axis the refusal must name.
func stBrokenAxes() map[string][]types.SettingsAxis {
	rootOnly, repeated, shared := stAxes(), stAxes(), stAxes()

	rootOnly[1].ConstraintOnly = []types.SettingsNodeKind{stRoot}
	repeated[1].Path = []types.SettingsNodeKind{stRoot, stGroup, stGroup}
	shared[1].Path = []types.SettingsNodeKind{stRoot, stSpace, stMember}

	return map[string][]types.SettingsAxis{
		"constraint-only root": rootOnly,
		"repeated kind":        repeated,
		"kind beyond the root": shared,
	}
}

// stBrokenDefaults are copies of the valid set whose default key breaks a rule.
func stBrokenDefaults() map[string]stBroken {
	return map[string]stBroken{
		"default without axis": stBroke(
			stLimit,
			func(s *types.SettingsSpec) { s.Axis = "" },
		),
		"default unknown axis": stBroke(
			stLimit,
			func(s *types.SettingsSpec) { s.Axis = stElsewhere },
		),
		"default constraint-only": stBroke(stLimit, func(s *types.SettingsSpec) {
			s.Axis, s.Nodes = stPeople, []types.SettingsNodeKind{stGroup}
		}),
		"default foreign kind": stBroke(
			stLimit,
			func(s *types.SettingsSpec) { s.Nodes = []types.SettingsNodeKind{stMember} },
		),
		"default tighten-only": stBroke(
			stLimit,
			func(s *types.SettingsSpec) { s.TightenOnly = true },
		),
		"duplicate key": {key: stLimit, specs: append(stSpecs(), stSpecs()[0])},
		"codec without default": stBroke(stFlag, func(s *types.SettingsSpec) {
			codec := *s.Codec

			codec.Default = nil
			s.Codec = &codec
		}),
		"codec default refused": stBroke(stLimit, func(s *types.SettingsSpec) {
			s.Codec = settings.Integer(0, stLimitMax, stLimitMax+1)
		}),
		"no codec": stBroke(
			stFlag,
			func(s *types.SettingsSpec) { s.Codec = nil },
		),
		"no name": {key: "", specs: stBreak(
			stFlag,
			func(s *types.SettingsSpec) { s.Name = "" },
		)},
		"unknown key kind": stBroke(
			stFlag,
			func(s *types.SettingsSpec) { s.Kind = "maybe" },
		),
	}
}

// stBrokenConstraints are copies of the valid set whose constraint key breaks a rule.
func stBrokenConstraints() map[string]stBroken {
	return map[string]stBroken{
		"constraint no operator": stBroke(
			stCeiling,
			func(s *types.SettingsSpec) { s.Op = "" },
		),
		"constraint no nodes": stBroke(
			stCeiling,
			func(s *types.SettingsSpec) { s.Nodes = nil },
		),
		"constraint unknown kind": stBroke(stCeiling, func(s *types.SettingsSpec) {
			s.Nodes = []types.SettingsNodeKind{stElsewhere}
		}),
		"constraint lockable": stBroke(
			stCeiling,
			func(s *types.SettingsSpec) { s.Lockable = true },
		),
		"union lockable": stBroke(stList, func(s *types.SettingsSpec) {
			s.Lockable, s.ResourceKind = true, stResourceKind
		}),
		"union tighten-only": stBroke(
			stList,
			func(s *types.SettingsSpec) { s.TightenOnly = true },
		),
		"strictest no order": stBroke(
			stCeiling,
			func(s *types.SettingsSpec) { s.Order = "" },
		),
		"tighten-only ancestor with a default": stBroke(
			stRegion,
			func(s *types.SettingsSpec) { s.Codec = settings.Text("eu") },
		),
		"unknown operator": stBroke(
			stCeiling,
			func(s *types.SettingsSpec) { s.Op = "most" },
		),
		"holder role off key": stBroke(stCeiling, func(s *types.SettingsSpec) {
			s.MinRoles = map[types.SettingsNodeKind]types.SettingsRole{
				stMember: {Name: stWriter, AdmitsHolder: true},
			}
		}),
		"role without name": stBroke(stCeiling, func(s *types.SettingsSpec) {
			s.MinRoles = map[types.SettingsNodeKind]types.SettingsRole{
				stRoot: {Name: "", AdmitsHolder: false},
			}
		}),
	}
}

// TestSettings_RegistryFindsItsKeys tests a valid registry's lookups.
//
// Why this test is important:
//   - Every resolve and edit check starts from the registry; a key or axis it cannot
//     find, or an unknown key it answers, misroutes every later step.
//
// What it tests:
//   - The valid fixture set builds and finds its keys and axes; an unknown key is
//     CodeInvalidInput.
//   - A default naming a subset of its axis path builds.
//   - Spec returns a copy: changing its roles or nodes changes nothing in the registry.
func TestSettings_RegistryFindsItsKeys(t *testing.T) {
	t.Parallel()

	reg := stRegistry(t)

	spec, err := reg.Spec(stLimit)
	require.NoError(t, err)
	assert.Equal(t, stPlaces, spec.Axis)

	axis, ok := reg.Axis(stPeople)
	require.True(t, ok)
	assert.True(t, axis.IsConstraintOnly(stGroup))

	_, err = reg.Spec("k.nope")
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "unknown key: %v", err)

	subset := stBreak(stLimit, func(s *types.SettingsSpec) {
		s.Nodes, s.MinRoles = []types.SettingsNodeKind{stRoot}, nil
	})

	_, err = settings.NewRegistry(stAxes(), subset)
	require.NoError(t, err, "a default may name a subset of its path")

	spec.MinRoles[stSpace] = types.SettingsRole{Name: "", AdmitsHolder: false}
	spec.Nodes = append(spec.Nodes, stMember)

	again, err := reg.Spec(stLimit)
	require.NoError(t, err)
	assert.Equal(t, stWriter, again.MinRoles[stSpace].Name, "a copy, not the registry's")
	assert.Empty(t, again.Nodes)
}

// TestSettings_RegistryRefusesIncompleteSpecs tests NewRegistry's axis discipline.
//
// Why this test is important:
//   - A key that breaks a rule must fail when the registry is built, at generation or
//     boot, never on a request; every later resolve and edit check trusts the registry.
//
// What it tests:
//   - Every broken copy (a default with no or an unknown axis, on a constraint-only or
//     foreign kind, or tighten-only; a constraint with no operator, no nodes or an
//     unknown kind; a lock outside a resource-qualified intersection; tighten-only on a
//     union; strictest with no order; a tighten-only ancestor key with a non-empty
//     default; a duplicate; no codec, a codec with no default or
//     a default its codec refuses; a holder role at a kind the key cannot be set at; an
//     unknown key kind) is CodeInvalidInput naming the key.
//   - An axis whose root is constraint-only, whose path repeats a kind, or that shares a
//     kind other than the root with another axis is CodeInvalidInput naming the axis.
func TestSettings_RegistryRefusesIncompleteSpecs(t *testing.T) {
	t.Parallel()

	for _, broken := range []map[string]stBroken{
		stBrokenDefaults(), stBrokenConstraints(),
	} {
		for name, test := range broken {
			_, err := settings.NewRegistry(stAxes(), test.specs)
			require.Error(t, err, name)
			assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), stNamedErr, name, err)
			assert.Contains(t, err.Error(), "settings: key "+test.key+": ", name)
		}
	}

	for name, axes := range stBrokenAxes() {
		_, err := settings.NewRegistry(axes, stSpecs())
		require.Error(t, err, name)
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), stNamedErr, name, err)
		assert.Contains(t, err.Error(), "settings: axis "+stPeople+": ", name)
	}
}

const (
	// stNamedErr labels an error assertion by its case name.
	stNamedErr = "%s: %v"

	// stElsewhere names an axis or node kind no fixture declares.
	stElsewhere = "elsewhere"

	// stInRange is an integer inside stLimit's bounds.
	stInRange = 5

	// stFraction is a number that is not an integer.
	stFraction = 1.5

	// stHalf is a number inside the unit interval.
	stHalf = 0.5

	// stTwo is a number above the unit interval.
	stTwo = 2

	// stSeven is the integer the typed key reads.
	stSeven = 7

	// stItemA is a string set member.
	stItemA = "a"

	// stHard is the strictest enum value.
	stHard = "hard"
)

// stCodecCase is a codec, a value it accepts and values it refuses.
type stCodecCase struct {
	codec *types.SettingsCodec
	good  *structpb.Value
	bad   []*structpb.Value
}

// stCodecCases are the built-in codecs, each with good and bad values.
func stCodecCases(enum *types.SettingsCodec) []stCodecCase {
	number, text := structpb.NewNumberValue, structpb.NewStringValue
	flag := structpb.NewBoolValue

	return []stCodecCase{
		{settings.Integer(0, stLimitMax, 1), number(stInRange), []*structpb.Value{
			number(stLimitMax + 1), number(stFraction), text("5"), number(math.NaN()),
		}},
		{settings.Number(0, 1, 0), number(stHalf), []*structpb.Value{
			number(stTwo), flag(true), number(math.NaN()),
		}},
		{settings.Bool(false), flag(true), []*structpb.Value{number(1)}},
		{enum, text(stHard), []*structpb.Value{text("loud")}},
		{settings.Text(""), text("r1"), []*structpb.Value{number(1)}},
		{settings.StringSet(), stStrings(stItemA), []*structpb.Value{text(stItemA)}},
	}
}

// TestSettings_CodecsNormalizeAndRefuse tests the built-in codecs.
//
// Why this test is important:
//   - Every stored and written value passes a codec; a value out of bounds or of the
//     wrong type must be refused before it can be folded.
//
// What it tests:
//   - Integer, Number, Bool, Enum, Text and StringSet accept a valid value and refuse
//     an out-of-bounds or mistyped one (NaN for the number codecs) with
//     CodeInvalidInput.
//   - StringSet normalizes to a sorted list without duplicates; Enum and Bool order
//     their values (false below true, enums by declared rank).
//   - Combine refuses a spec with no codec with CodeInvalidInput, never a panic.
func TestSettings_CodecsNormalizeAndRefuse(t *testing.T) {
	t.Parallel()

	enum := settings.Enum("soft", "shadow", "soft", stHard)

	for _, test := range stCodecCases(enum) {
		_, err := test.codec.Normalize(test.good)
		require.NoError(t, err, test.codec.Name)

		for _, bad := range test.bad {
			_, err = test.codec.Normalize(bad)
			assert.True(
				t,
				apperr.Is(err, apperr.CodeInvalidInput),
				stNamedErr,
				test.codec.Name,
				err,
			)
		}
	}

	set, err := settings.StringSet().Normalize(stStrings("b", stItemA, "b"))
	require.NoError(t, err)
	assert.Equal(t, []any{stItemA, "b"}, set.AsInterface())
	assert.Negative(
		t,
		enum.Compare(structpb.NewStringValue("shadow"), structpb.NewStringValue(stHard)),
	)
	assert.Negative(
		t,
		settings.Bool(true).
			Compare(structpb.NewBoolValue(false), structpb.NewBoolValue(true)),
	)

	codecless := stSpec(stCeiling, types.SettingsConstraint, nil)

	codecless.Op, codecless.Order = types.SettingsStrictest, types.SettingsOrderLower

	_, err = settings.Combine(&codecless, nil)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "no codec: %v", err)
}

// stTypedRead is one typed accessor with a value it reads and one it refuses.
type stTypedRead struct {
	read func(value *structpb.Value) (any, error)
	good *structpb.Value
	bad  *structpb.Value
	want any
}

// stTypedReads are the typed accessors, by name.
func stTypedReads() map[string]stTypedRead {
	return map[string]stTypedRead{
		"int value": {
			read: func(v *structpb.Value) (any, error) { return settings.IntValue(v) },
			good: structpb.NewNumberValue(stSeven),
			bad:  structpb.NewStringValue("7"),
			want: int64(stSeven),
		},
		"float value": {
			read: func(v *structpb.Value) (any, error) { return settings.FloatValue(v) },
			good: structpb.NewNumberValue(stHalf),
			bad:  structpb.NewBoolValue(true),
			want: stHalf,
		},
		"bool value": {
			read: func(v *structpb.Value) (any, error) { return settings.BoolValue(v) },
			good: structpb.NewBoolValue(true),
			bad:  structpb.NewNumberValue(1),
			want: true,
		},
		"string value": {
			read: func(v *structpb.Value) (any, error) { return settings.StringValue(v) },
			good: structpb.NewStringValue(stItemA),
			bad:  structpb.NewNumberValue(1),
			want: stItemA,
		},
		"strings value": {
			read: func(v *structpb.Value) (any, error) { return settings.StringsValue(v) },
			good: stStrings(stItemA),
			bad:  structpb.NewStringValue(stItemA),
			want: []string{stItemA},
		},
	}
}

// stResolvedFor is a resolved value of key with no provenance.
func stResolvedFor(key string, value *structpb.Value) types.SettingsResolved {
	none := types.SettingsNode{Kind: "", ID: ""}

	return types.SettingsResolved{
		Value:    value,
		Key:      key,
		Resource: "",
		Shadowed: nil,
		Applied:  nil,
		Binding:  nil,
		Commits:  nil,
		Source:   none,
		LockedBy: none,
	}
}

// TestSettings_KeyReadsATypedValue tests a typed Key over a resolved value.
//
// Why this test is important:
//   - Product code reads settings through typed keys; a mistyped stored value, or a
//     value resolved for another key, must surface as a coded error, not a zero value
//     or another key's setting.
//
// What it tests:
//   - Key.Name is the key's name; an integer key reads its own number value.
//   - Key.Get on a value resolved for another key is CodeInvalidInput naming both keys.
//   - Every typed accessor reads its own kind and refuses another with CodeInvalidInput.
func TestSettings_KeyReadsATypedValue(t *testing.T) {
	t.Parallel()

	key := settings.NewKey(stLimit, settings.IntValue)
	assert.Equal(t, stLimit, key.Name())

	own := stResolvedFor(stLimit, structpb.NewNumberValue(stSeven))

	got, err := key.Get(&own)
	require.NoError(t, err)
	assert.Equal(t, int64(stSeven), got)

	other := stResolvedFor(stCeiling, structpb.NewNumberValue(stSeven))

	_, err = key.Get(&other)
	require.Error(t, err)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "other key: %v", err)
	assert.Contains(t, err.Error(), stLimit)
	assert.Contains(t, err.Error(), stCeiling)

	for name, test := range stTypedReads() {
		value, err := test.read(test.good)
		require.NoError(t, err, name)
		assert.Equal(t, test.want, value, name)

		_, err = test.read(test.bad)
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), stNamedErr, name, err)
	}
}

// stStrings builds a list value of strings.
func stStrings(items ...string) *structpb.Value {
	values := make([]*structpb.Value, len(items))
	for at, item := range items {
		values[at] = structpb.NewStringValue(item)
	}

	return structpb.NewListValue(&structpb.ListValue{Values: values})
}
