package unit_test

import (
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
	// stCeiling is a strictest constraint (lower binds) on root, space and group.
	stCeiling = "k.ceiling"
	// stList is a union constraint over string sets.
	stList = "k.list"
	// stAllowed is a resource-qualified, lockable, tighten-only intersection.
	stAllowed = "k.allowed"
	// stRegion is a tighten-only strictest constraint with the ancestor order.
	stRegion = "k.region"
	// stFlag is an all constraint over booleans.
	stFlag = "k.flag"
	// stNote is a text default on people.
	stNote = "k.note"
	// stDenied is a resource-qualified union.
	stDenied = "k.denied"
	// stWriter is the role that admits its holders at a space.
	stWriter = "writer"
	// stResourceKind is the resource kind of stAllowed.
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
		settings.Integer(0, stLimitMax, stLimitMax),
	)

	ceiling.Op, ceiling.Order = types.SettingsStrictest, types.SettingsOrderLower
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

	flag.Op, flag.Nodes = types.SettingsAll, []types.SettingsNodeKind{
		stRoot,
		stSpace,
		stGroup,
	}

	note := stSpec(stNote, types.SettingsDefault, settings.Text(""))

	note.Axis = stPeople

	denied := stSpec(stDenied, types.SettingsConstraint, settings.Bool(false))

	denied.Op, denied.ResourceKind = types.SettingsUnion, stResourceKind
	denied.Nodes = []types.SettingsNodeKind{stRoot, stSpace}

	return []types.SettingsSpec{limit, ceiling, list, allowed, region, flag, note, denied}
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

// stBrokenDefaults are copies of the valid set whose default key breaks a rule.
func stBrokenDefaults() map[string][]types.SettingsSpec {
	return map[string][]types.SettingsSpec{
		"default without axis": stBreak(
			stLimit,
			func(s *types.SettingsSpec) { s.Axis = "" },
		),
		"default unknown axis": stBreak(
			stLimit,
			func(s *types.SettingsSpec) { s.Axis = stElsewhere },
		),
		"default constraint-only": stBreak(stLimit, func(s *types.SettingsSpec) {
			s.Axis, s.Nodes = stPeople, []types.SettingsNodeKind{stGroup}
		}),
		"default foreign kind": stBreak(
			stLimit,
			func(s *types.SettingsSpec) { s.Nodes = []types.SettingsNodeKind{stMember} },
		),
		"default tighten-only": stBreak(
			stLimit,
			func(s *types.SettingsSpec) { s.TightenOnly = true },
		),
		"duplicate key": append(stSpecs(), stSpecs()[0]),
		"no codec": stBreak(
			stFlag,
			func(s *types.SettingsSpec) { s.Codec = nil },
		),
		"no name": stBreak(
			stFlag,
			func(s *types.SettingsSpec) { s.Name = "" },
		),
		"unknown key kind": stBreak(
			stFlag,
			func(s *types.SettingsSpec) { s.Kind = "maybe" },
		),
	}
}

// stBrokenConstraints are copies of the valid set whose constraint key breaks a rule.
func stBrokenConstraints() map[string][]types.SettingsSpec {
	return map[string][]types.SettingsSpec{
		"constraint no operator": stBreak(
			stCeiling,
			func(s *types.SettingsSpec) { s.Op = "" },
		),
		"constraint no nodes": stBreak(
			stCeiling,
			func(s *types.SettingsSpec) { s.Nodes = nil },
		),
		"constraint unknown kind": stBreak(stCeiling, func(s *types.SettingsSpec) {
			s.Nodes = []types.SettingsNodeKind{stElsewhere}
		}),
		"constraint lockable": stBreak(
			stCeiling,
			func(s *types.SettingsSpec) { s.Lockable = true },
		),
		"union lockable": stBreak(stList, func(s *types.SettingsSpec) {
			s.Lockable, s.ResourceKind = true, stResourceKind
		}),
		"union tighten-only": stBreak(
			stList,
			func(s *types.SettingsSpec) { s.TightenOnly = true },
		),
		"strictest no order": stBreak(
			stCeiling,
			func(s *types.SettingsSpec) { s.Order = "" },
		),
		"unknown operator": stBreak(
			stCeiling,
			func(s *types.SettingsSpec) { s.Op = "most" },
		),
		"holder role off key": stBreak(stCeiling, func(s *types.SettingsSpec) {
			s.MinRoles = map[types.SettingsNodeKind]types.SettingsRole{
				stMember: {Name: stWriter, AdmitsHolder: true},
			}
		}),
		"role without name": stBreak(stCeiling, func(s *types.SettingsSpec) {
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
//     union; strictest with no order; a duplicate; no codec; a holder role at a kind the
//     key cannot be set at; an unknown key kind) is CodeInvalidInput.
//   - An axis whose root is constraint-only is CodeInvalidInput naming the axis.
func TestSettings_RegistryRefusesIncompleteSpecs(t *testing.T) {
	t.Parallel()

	for _, broken := range []map[string][]types.SettingsSpec{
		stBrokenDefaults(), stBrokenConstraints(),
	} {
		for name, specs := range broken {
			_, err := settings.NewRegistry(stAxes(), specs)
			assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "%s: %v", name, err)
		}
	}

	badAxes := stAxes()

	badAxes[1].ConstraintOnly = []types.SettingsNodeKind{stRoot}

	_, err := settings.NewRegistry(badAxes, stSpecs())
	require.Error(t, err)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "root: %v", err)
	assert.Contains(t, err.Error(), stPeople)
}

const (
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
			number(stLimitMax + 1), number(stFraction), text("5"),
		}},
		{settings.Number(0, 1, 0), number(stHalf), []*structpb.Value{
			number(stTwo), flag(true),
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
//     an out-of-bounds or mistyped one with CodeInvalidInput.
//   - StringSet normalizes to a sorted list without duplicates; Enum and Bool order
//     their values (false below true, enums by declared rank).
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
				"%s: %v",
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
}

// TestSettings_KeyReadsATypedValue tests a typed Key over a resolved value.
//
// Why this test is important:
//   - Product code reads settings through typed keys; a mistyped stored value must
//     surface as a coded error, not a zero value.
//
// What it tests:
//   - An integer key reads a number value; a string value is CodeInvalidInput.
func TestSettings_KeyReadsATypedValue(t *testing.T) {
	t.Parallel()

	none := types.SettingsNode{Kind: "", ID: ""}
	key := settings.NewKey(stLimit, settings.IntValue)
	resolved := types.SettingsResolved{
		Value:    structpb.NewNumberValue(stSeven),
		Key:      stLimit,
		Resource: "",
		Shadowed: nil,
		Applied:  nil,
		Binding:  nil,
		Commits:  nil,
		Source:   none,
		LockedBy: none,
	}

	got, err := key.Get(&resolved)
	require.NoError(t, err)
	assert.Equal(t, int64(stSeven), got)

	resolved.Value = structpb.NewStringValue("7")
	_, err = key.Get(&resolved)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "mistyped: %v", err)
}

// stStrings builds a list value of strings.
func stStrings(items ...string) *structpb.Value {
	values := make([]*structpb.Value, len(items))
	for at, item := range items {
		values[at] = structpb.NewStringValue(item)
	}

	return structpb.NewListValue(&structpb.ListValue{Values: values})
}
