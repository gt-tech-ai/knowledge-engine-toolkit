package unit_test

import (
	"context"
	"slices"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"
	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/settings"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

// The fixture graph: root r is shared; space s is under r on places; groups g1 and g2
// are under r on people, and member u under both groups.

// stR is the shared root.
func stR() types.SettingsNode { return types.SettingsNode{Kind: stRoot, ID: "r"} }

// stS is space s, under r on places.
func stS() types.SettingsNode { return types.SettingsNode{Kind: stSpace, ID: "s"} }

// stG1 is group g1, under r on people.
func stG1() types.SettingsNode { return types.SettingsNode{Kind: stGroup, ID: "g1"} }

// stG2 is group g2, under r on people.
func stG2() types.SettingsNode { return types.SettingsNode{Kind: stGroup, ID: "g2"} }

// stU is member u, under both groups.
func stU() types.SettingsNode { return types.SettingsNode{Kind: stMember, ID: "u"} }

const (
	// stM1, stM2 and stM3 are resources of stAllowed and stDenied.
	stM1 = "m1"
	stM2 = "m2"
	stM3 = "m3"

	// stLow, stMid, stHigh and stTop are numeric values, loosest last for a ceiling.
	stLow  = 20
	stMid  = 30
	stHigh = 40
	stTop  = 50

	// stLockCommit is the commit of a lock entry.
	stLockCommit = "c-lock"
)

// stRequest is the request of member u in space s.
func stRequest() types.SettingsContext {
	return types.SettingsContext{Leaves: []types.SettingsNode{stS(), stU()}}
}

// stApplicable is the graph's answer for stRequest.
func stApplicable() map[string][]types.SettingsNode {
	return map[string][]types.SettingsNode{
		stPlaces: {stR(), stS()},
		stPeople: {stR(), stG1(), stG2(), stU()},
	}
}

// stAncestors answers SettingsGraph.Ancestors over the fixture graph.
func stAncestors(
	_ context.Context,
	axis string,
	node types.SettingsNode,
) ([]types.SettingsNode, error) {
	switch {
	case node == stR():
		return nil, nil
	case axis == stPlaces && node == stS():
		return []types.SettingsNode{stR()}, nil
	case axis == stPeople && node.Kind == stGroup:
		return []types.SettingsNode{stR()}, nil
	case axis == stPeople && node == stU():
		return []types.SettingsNode{stR(), stG1(), stG2()}, nil
	default:
		return nil, nil
	}
}

// stEntry builds an entry.
func stEntry(
	node types.SettingsNode,
	resource string,
	value *structpb.Value,
	locked bool,
	commit string,
) types.SettingsEntry {
	return types.SettingsEntry{
		Value:    value,
		Node:     node,
		Resource: resource,
		Commit:   commit,
		Locked:   locked,
	}
}

// stNum and stTrue are value shorthands.
func stNum(n float64) *structpb.Value { return structpb.NewNumberValue(n) }
func stTrue() *structpb.Value         { return structpb.NewBoolValue(true) }

// stWorld is an engine over mocked graph and entries.
type stWorld struct {
	// graph is the mocked graph; Applicable and Ancestors answer from the fixture.
	graph *mocks.MockSettingsGraph
	// engine is the engine under test.
	engine *settings.Engine
}

// stAtFunc is SettingsEntries.At as a function.
type stAtFunc func(
	ctx context.Context, nodes []types.SettingsNode, key, resource string,
) ([]types.SettingsEntry, error)

// stAt answers SettingsEntries.At from stored, in reverse: the engine must order the
// entries itself.
func stAt(stored map[string][]types.SettingsEntry) stAtFunc {
	return func(
		_ context.Context, nodes []types.SettingsNode, key, resource string,
	) ([]types.SettingsEntry, error) {
		var out []types.SettingsEntry

		for _, entry := range stored[key] {
			if slices.Contains(nodes, entry.Node) &&
				(resource == "*" || entry.Resource == resource) {
				out = append(out, entry)
			}
		}

		slices.Reverse(out)

		return out, nil
	}
}

// stNew builds an engine whose store holds stored, per key.
func stNew(t *testing.T, stored map[string][]types.SettingsEntry) *stWorld {
	t.Helper()

	ctrl := gomock.NewController(t)
	graph := mocks.NewMockSettingsGraph(ctrl)
	store := mocks.NewMockSettingsEntries(ctrl)

	graph.EXPECT().
		Applicable(gomock.Any(), gomock.Any()).
		Return(stApplicable(), nil).
		AnyTimes()
	graph.EXPECT().
		Ancestors(gomock.Any(), gomock.Any(), gomock.Any()).
		DoAndReturn(stAncestors).
		AnyTimes()
	store.EXPECT().
		At(gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any()).
		DoAndReturn(stAt(stored)).
		AnyTimes()

	return &stWorld{graph: graph, engine: settings.New(stRegistry(t), graph, store)}
}

// resolve resolves key for stRequest, failing the test on an error.
func (w *stWorld) resolve(t *testing.T, key, resource string) types.SettingsResolved {
	t.Helper()

	res, err := w.engine.Resolve(context.Background(), stRequest(), key, resource)
	require.NoError(t, err)

	return res
}

// TestSettings_ResolveDefaultWalksTheAxis tests Resolve on default keys.
//
// Why this test is important:
//   - Every inherited setting reads this walk; a wrong winner or a lost lock changes
//     what every request below a node sees.
//
// What it tests:
//   - The deepest entry wins with its node as Source.
//   - A lock at the root wins, names LockedBy, and shadows the entry below it.
//   - A lock-only entry locks the registry default.
//   - No entry gives the codec default with the zero Source.
//   - The default walk never asks the store for a constraint-only node: a group entry
//     on the people path, which the store would return if asked, does not win.
func TestSettings_ResolveDefaultWalksTheAxis(t *testing.T) {
	t.Parallel()

	childEntry := stEntry(stS(), "", stNum(stLow), false, "c2")

	deepest := stNew(t, map[string][]types.SettingsEntry{stLimit: {
		stEntry(stR(), "", stNum(stTop), false, "c1"),
		childEntry,
	}}).resolve(t, stLimit, "")
	assert.InDelta(t, stLow, deepest.Value.GetNumberValue(), 0)
	assert.Equal(t, stS(), deepest.Source)
	assert.True(t, deepest.LockedBy.IsZero())

	locked := stNew(t, map[string][]types.SettingsEntry{stLimit: {
		stEntry(stR(), "", stNum(stTop), true, "c1"),
		childEntry,
	}}).resolve(t, stLimit, "")
	assert.InDelta(t, stTop, locked.Value.GetNumberValue(), 0)
	assert.Equal(t, stR(), locked.Source)
	assert.Equal(t, stR(), locked.LockedBy)
	assert.Equal(t, []types.SettingsEntry{childEntry}, locked.Shadowed)

	lockOnly := stNew(t, map[string][]types.SettingsEntry{stLimit: {
		stEntry(stR(), "", nil, true, "c1"),
		childEntry,
	}}).resolve(t, stLimit, "")
	assert.InDelta(t, stLimitDefault, lockOnly.Value.GetNumberValue(), 0)
	assert.True(t, lockOnly.Source.IsZero())
	assert.Equal(t, stR(), lockOnly.LockedBy)
	assert.Len(t, lockOnly.Shadowed, 1)

	none := stNew(t, nil).resolve(t, stLimit, "")
	assert.InDelta(t, stLimitDefault, none.Value.GetNumberValue(), 0)
	assert.True(t, none.Source.IsZero())

	skipped := stNew(t, map[string][]types.SettingsEntry{stNote: {
		stEntry(stR(), "", structpb.NewStringValue("root"), false, ""),
		stEntry(stG1(), "", structpb.NewStringValue("group"), false, ""),
	}}).resolve(t, stNote, "")
	assert.Equal(t, "root", skipped.Value.GetStringValue())
	assert.Equal(t, stR(), skipped.Source)
}

// TestSettings_ResolveConstraintFoldsEveryValue tests Resolve on constraint keys.
//
// Why this test is important:
//   - A constraint is enforced at every node that applies, on both axes; a missed node
//     or a wrong binding lets a request escape a limit someone set.
//
// What it tests:
//   - Strictest folds entries from both axes, lists every one in Applied in axis
//     order, root first, and binds the strictest node.
//   - All binds its false value; union joins sets; the ancestor order binds the value
//     nearest the root.
//   - No entry gives the codec default.
func TestSettings_ResolveConstraintFoldsEveryValue(t *testing.T) {
	t.Parallel()

	ceiling := stNew(t, map[string][]types.SettingsEntry{stCeiling: {
		stEntry(stG2(), "", stNum(stHigh), false, ""),
		stEntry(stR(), "", stNum(stTop), false, ""),
		stEntry(stG1(), "", stNum(stMid), false, ""),
		stEntry(stS(), "", stNum(stLow), false, ""),
	}}).resolve(t, stCeiling, "")
	assert.InDelta(t, stLow, ceiling.Value.GetNumberValue(), 0)
	assert.Equal(t, []types.SettingsNode{stS()}, ceiling.Binding)

	order := make([]types.SettingsNode, 0, len(ceiling.Applied))
	for _, applied := range ceiling.Applied {
		order = append(order, applied.Entry.Node)
	}

	assert.Equal(t, []types.SettingsNode{stR(), stS(), stG1(), stG2()}, order)

	flag := stNew(t, map[string][]types.SettingsEntry{stFlag: {
		stEntry(stR(), "", stTrue(), false, ""),
		stEntry(stG2(), "", structpb.NewBoolValue(false), false, ""),
	}}).resolve(t, stFlag, "")
	assert.False(t, flag.Value.GetBoolValue())
	assert.Equal(t, []types.SettingsNode{stG2()}, flag.Binding)

	list := stNew(t, map[string][]types.SettingsEntry{stList: {
		stEntry(stR(), "", stStrings("a"), false, ""),
		stEntry(stU(), "", stStrings("b"), false, ""),
	}}).resolve(t, stList, "")
	assert.Equal(t, []any{"a", "b"}, list.Value.AsInterface())

	region := stNew(t, map[string][]types.SettingsEntry{stRegion: {
		stEntry(stR(), "", structpb.NewStringValue("r1"), false, ""),
		stEntry(stS(), "", structpb.NewStringValue("r2"), false, ""),
	}}).resolve(t, stRegion, "")
	assert.Equal(t, "r1", region.Value.GetStringValue())
	assert.Equal(t, []types.SettingsNode{stR()}, region.Binding)

	none := stNew(t, nil).resolve(t, stCeiling, "")
	assert.InDelta(t, stLimitDefault, none.Value.GetNumberValue(), 0)
	assert.Empty(t, none.Binding)
}

// TestSettings_ResolveOptionalBoolSkipsUnset tests a default over a boolean that may be
// unset.
//
// Why this test is important:
//   - An unset entry means no one decided at that node; if it counted as a value it
//     would hide the decision an ancestor made, and the Go walk would disagree with
//     the Python fold, which skips a null.
//
// What it tests:
//   - With no entry the key resolves to the registry default, null, with the zero
//     Source.
//   - A root entry false resolves to false with the root as Source.
//   - A null entry below it is no value: the walk skips it, and false still wins
//     from the root.
func TestSettings_ResolveOptionalBoolSkipsUnset(t *testing.T) {
	t.Parallel()

	none := stNew(t, nil).resolve(t, stOptional, "")
	require.NotNil(t, none.Value)

	_, isNull := none.Value.GetKind().(*structpb.Value_NullValue)
	assert.True(t, isNull, "the registry default is null")
	assert.True(t, none.Source.IsZero())

	rootFalse := stEntry(stR(), "", structpb.NewBoolValue(false), false, "")

	set := stNew(t, map[string][]types.SettingsEntry{stOptional: {rootFalse}}).
		resolve(t, stOptional, "")
	assert.Equal(t, false, set.Value.AsInterface())
	assert.Equal(t, stR(), set.Source)

	skipped := stNew(t, map[string][]types.SettingsEntry{stOptional: {
		rootFalse,
		stEntry(stS(), "", structpb.NewNullValue(), false, ""),
	}}).resolve(t, stOptional, "")
	assert.Equal(t, false, skipped.Value.AsInterface())
	assert.Equal(t, stR(), skipped.Source)
}

// TestSettings_ResolveUnionsNumberSets tests a union constraint over whole-number sets.
//
// Why this test is important:
//   - A set of whole numbers folded as text would lose every member (Go read numbers
//     as empty strings) or order 100 before 9; the resolved set is what callers
//     enforce.
//
// What it tests:
//   - Root [50, 80] and member [90, 80] resolve through Engine.Resolve to
//     [50, 80, 90], read with a Key over IntsValue, both nodes binding.
func TestSettings_ResolveUnionsNumberSets(t *testing.T) {
	t.Parallel()

	res := stNew(t, map[string][]types.SettingsEntry{stNumberSet: {
		stEntry(stR(), "", stNumbers(stFifty, stEighty), false, ""),
		stEntry(stU(), "", stNumbers(stNinety, stEighty), false, ""),
	}}).resolve(t, stNumberSet, "")

	got, err := settings.NewKey(stNumberSet, settings.IntsValue).Get(&res)
	require.NoError(t, err)
	assert.Equal(t, []int64{stFifty, stEighty, stNinety}, got)
	assert.Equal(t, []types.SettingsNode{stR(), stU()}, res.Binding)
}

// TestSettings_ResolveCarriesCommits tests the commits a resolve reports.
//
// Why this test is important:
//   - A resolved value is pinned to the versions it came from; a missing commit breaks
//     the audit trail from a request back to the write that shaped it.
//
// What it tests:
//   - A locked default reports the commits of its source, its lock and the entries it
//     shadows, once each, in walk order; an overridden ancestor's commit is left out.
//   - A constraint reports every applied entry's commit.
func TestSettings_ResolveCarriesCommits(t *testing.T) {
	t.Parallel()

	world := stNew(t, map[string][]types.SettingsEntry{
		stLimit: {
			stEntry(stR(), "", nil, true, stLockCommit),
			stEntry(stS(), "", stNum(stLow), false, "shadowed"),
		},
		stCeiling: {
			stEntry(stR(), "", stNum(stTop), false, "a"),
			stEntry(stS(), "", stNum(stLow), false, "b"),
			stEntry(stG1(), "", stNum(stMid), false, "a"),
		},
	})

	assert.Equal(
		t, []string{stLockCommit, "shadowed"}, world.resolve(t, stLimit, "").Commits,
	)
	assert.Equal(t, []string{"a", "b"}, world.resolve(t, stCeiling, "").Commits)

	overridden := stNew(t, map[string][]types.SettingsEntry{stLimit: {
		stEntry(stR(), "", stNum(stTop), false, "old"),
		stEntry(stS(), "", stNum(stLow), false, "new"),
	}}).resolve(t, stLimit, "")
	assert.Equal(t, []string{"new"}, overridden.Commits)
}

// TestSettings_ResolvePassesErrorsThrough tests Resolve's errors.
//
// Why this test is important:
//   - The caller decides retry and transport status from the code; the engine must not
//     re-code a graph or store failure, and must refuse a request it cannot answer.
//
// What it tests:
//   - A graph error and a store error come back with their codes.
//   - An unknown key, a resource on an unqualified key and a qualified key without a
//     resource are CodeInvalidInput.
func TestSettings_ResolvePassesErrorsThrough(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	graph := mocks.NewMockSettingsGraph(ctrl)
	store := mocks.NewMockSettingsEntries(ctrl)
	engine := settings.New(stRegistry(t), graph, store)
	ctx := context.Background()

	graph.EXPECT().
		Applicable(gomock.Any(), gomock.Any()).
		Return(nil, apperr.Unavailable("graph down"))

	_, err := engine.Resolve(ctx, stRequest(), stLimit, "")
	assert.True(t, apperr.Is(err, apperr.CodeUnavailable), "graph: %v", err)

	graph.EXPECT().Applicable(gomock.Any(), gomock.Any()).Return(stApplicable(), nil)
	store.EXPECT().
		At(gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any()).
		Return(nil, apperr.Timeout("slow"))

	_, err = engine.Resolve(ctx, stRequest(), stLimit, "")
	assert.True(t, apperr.Is(err, apperr.CodeTimeout), "store: %v", err)

	bad := []struct{ key, resource string }{
		{key: "k.nope", resource: ""},
		{key: stLimit, resource: stM1},
		{key: stAllowed, resource: ""},
	}
	for _, request := range bad {
		_, err = engine.Resolve(ctx, stRequest(), request.key, request.resource)
		assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "%v: %v", request, err)
	}

	_, err = engine.ResolveSet(ctx, stRequest(), stLimit)
	assert.True(
		t,
		apperr.Is(err, apperr.CodeInvalidInput),
		"set of an unqualified key: %v",
		err,
	)
}

// TestSettings_ResolveQualifiedIntersectionHasAUniverse tests when a resource-qualified
// intersection is the universe and when it is empty.
//
// Why this test is important:
//   - "Any resource" and "no resource" are opposite answers; confusing a node that does
//     not restrict with one that allows nothing would grant or deny every resource.
//
// What it tests:
//   - No entry, or only the bare entry, is the universe; Resolve admits any resource.
//   - Disjoint restricting nodes give the empty set, not the universe.
func TestSettings_ResolveQualifiedIntersectionHasAUniverse(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	bare := []types.SettingsEntry{stEntry(stR(), "", nil, false, "")}

	for _, stored := range [][]types.SettingsEntry{nil, bare} {
		world := stNew(t, map[string][]types.SettingsEntry{stAllowed: stored})
		set, err := world.engine.ResolveSet(ctx, stRequest(), stAllowed)
		require.NoError(t, err)
		assert.True(t, set.Universe)
		assert.Empty(t, set.Members)
		assert.True(t, world.resolve(t, stAllowed, stM1).Value.GetBoolValue())
	}

	disjoint := stNew(t, map[string][]types.SettingsEntry{stAllowed: {
		stEntry(stR(), stM1, stTrue(), false, ""),
		stEntry(stS(), stM2, stTrue(), false, ""),
	}})
	set, err := disjoint.engine.ResolveSet(ctx, stRequest(), stAllowed)
	require.NoError(t, err)
	assert.False(t, set.Universe)
	assert.Empty(t, set.Members)
}

// TestSettings_ResolveQualifiedSetsHoldTheirMembers tests the members of a
// resource-qualified intersection and union.
//
// Why this test is important:
//   - Each member decides one resource's access; a node left out of Applied or a wrong
//     Binding hides who excluded a resource, and a leaked entry admits the wrong one.
//
// What it tests:
//   - With restricting nodes, a resource is in when every one holds it; Applied lists
//     each restricting node with Holds, Binding the ones that leave it out, across both
//     axes.
//   - Each member carries its own entries' commits; an entry for one resource never
//     applies to another.
//   - A qualified union holds every resource with an entry; the bare entry adds none.
func TestSettings_ResolveQualifiedSetsHoldTheirMembers(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	world := stNew(t, map[string][]types.SettingsEntry{stAllowed: {
		stEntry(stR(), stM1, stTrue(), false, "r1"),
		stEntry(stR(), stM2, stTrue(), false, "r2"),
		stEntry(stS(), stM2, stTrue(), false, "s2"),
		stEntry(stS(), stM3, stTrue(), false, "s3"),
		stEntry(stG1(), stM2, stTrue(), false, "g2"),
	}})

	set, err := world.engine.ResolveSet(ctx, stRequest(), stAllowed)
	require.NoError(t, err)
	assert.False(t, set.Universe)
	require.Contains(t, set.Members, stM2)
	assert.Len(t, set.Members, 1)
	assert.Equal(t, []string{"r2", "s2", "g2"}, set.Members[stM2].Commits)

	excluded := world.resolve(t, stAllowed, stM1)
	restricting := []types.SettingsNode{stR(), stS(), stG1()}

	assert.False(t, excluded.Value.GetBoolValue())
	assert.Equal(t, []types.SettingsNode{stS(), stG1()}, excluded.Binding)
	require.Len(t, excluded.Applied, len(restricting))
	assert.True(t, excluded.Applied[0].Holds)
	assert.Equal(t, stR(), excluded.Applied[0].Entry.Node)
	assert.False(t, excluded.Applied[1].Holds)

	denied := stNew(t, map[string][]types.SettingsEntry{stDenied: {
		stEntry(stR(), stM1, stTrue(), false, ""),
		stEntry(stS(), stM2, stTrue(), false, ""),
		stEntry(stS(), "", nil, false, ""),
	}})

	set, err = denied.engine.ResolveSet(ctx, stRequest(), stDenied)
	require.NoError(t, err)
	assert.False(t, set.Universe)
	assert.ElementsMatch(t, []string{stM1, stM2}, keysOf(set.Members))
	assert.False(t, denied.resolve(t, stDenied, stM3).Value.GetBoolValue())
	assert.True(t, denied.resolve(t, stDenied, stM2).Value.GetBoolValue())
}

// TestSettings_ResolveLeavesTheStoresReplyAlone tests what Resolve does with the
// slices its collaborators return.
//
// Why this test is important:
//   - A consumer's graph or store may answer from a cached slice; an engine that
//     filters or sorts it in place corrupts the next request's answer.
//   - A graph and a registry that disagree on an axis name must fail loudly, not
//     resolve everything to registry defaults.
//
// What it tests:
//   - A store reply out of order and naming a node the engine did not ask for
//     resolves as if filtered and ordered, and the reply is unchanged afterwards.
//   - An axis name the registry does not declare is CodeInternal.
func TestSettings_ResolveLeavesTheStoresReplyAlone(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	reply := []types.SettingsEntry{
		stEntry(stG1(), "", structpb.NewStringValue("group"), false, ""),
		stEntry(stU(), "", structpb.NewStringValue("member"), false, ""),
		stEntry(stR(), "", structpb.NewStringValue("root"), false, ""),
	}
	before := slices.Clone(reply)

	ctrl := gomock.NewController(t)
	graph := mocks.NewMockSettingsGraph(ctrl)
	store := mocks.NewMockSettingsEntries(ctrl)

	graph.EXPECT().
		Applicable(gomock.Any(), gomock.Any()).
		Return(stApplicable(), nil).
		Times(1)
	store.EXPECT().
		At(gomock.Any(), gomock.Any(), stNote, "").
		Return(reply, nil).
		Times(1)

	engine := settings.New(stRegistry(t), graph, store)
	got, err := engine.Resolve(ctx, stRequest(), stNote, "")
	require.NoError(t, err)
	assert.Equal(t, "member", got.Value.GetStringValue())
	assert.Equal(t, stU(), got.Source)
	assert.Equal(t, before, reply)

	graph.EXPECT().
		Applicable(gomock.Any(), gomock.Any()).
		Return(map[string][]types.SettingsNode{stElsewhere: {stR()}}, nil).
		Times(1)

	_, err = engine.Resolve(ctx, stRequest(), stNote, "")
	assert.True(t, apperr.Is(err, apperr.CodeInternal), "unknown axis: %v", err)
}

// keysOf lists a map's keys.
func keysOf(m map[string]types.SettingsResolved) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}

	return out
}
