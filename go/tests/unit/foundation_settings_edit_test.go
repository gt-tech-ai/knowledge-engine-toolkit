package unit_test

import (
	"context"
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

// stCaseOf labels a table case by its index.
const stCaseOf = "case %d"

// stNewText is the text value every edit of stLabel writes.
const stNewText = "new"

// stCaller is the caller every edit check asks about.
func stCaller() types.SettingsCaller { return types.SettingsCaller{ID: "caller"} }

// stDecision is an expected decision.
func stDecision(
	reason types.SettingsEditReason,
	by types.SettingsNode,
	resource string,
) types.SettingsEditDecision {
	return types.SettingsEditDecision{
		By:       by,
		Resource: resource,
		Reason:   reason,
		Allowed:  reason == types.SettingsReasonNone,
	}
}

// stAllowedDecision is the decision of an allowed edit.
func stAllowedDecision() types.SettingsEditDecision {
	return stDecision(types.SettingsReasonNone, types.SettingsNode{Kind: "", ID: ""}, "")
}

// stLockedLimitAt is a store with stLimit locked at node.
func stLockedLimitAt(node types.SettingsNode) map[string][]types.SettingsEntry {
	return map[string][]types.SettingsEntry{
		stLimit: {stEntry(node, "", stNum(stTop), true, "")},
	}
}

// stEditCase is one CanEdit case: the store, the key and node edited, whether the
// caller administers the node and holds the writer role, and the decision expected.
type stEditCase struct {
	stored map[string][]types.SettingsEntry
	key    string
	node   types.SettingsNode
	want   types.SettingsEditDecision
	admin  bool
	holds  bool
}

// TestSettings_CanEditRefusesInFixedOrder tests CanEdit's order of refusals.
//
// Why this test is important:
//   - The console shows the refusal reason and the server enforces it; a caller who
//     fails two rules must get the same reason every time, from both.
//
// What it tests:
//   - A default at a constraint-only kind, or a constraint at a kind it does not list,
//     is KEY_NOT_AT_NODE before any graph call.
//   - A caller who neither administers the node nor holds a role that admits holders
//     is NOT_NODE_ADMIN even when the key is also locked.
//   - An administrator below a lock is LOCKED with By the locking ancestor, before the
//     role check; a lock at the node itself does not refuse.
//   - An administrator without the key's role is BELOW_MIN_ROLE; with it, allowed.
func TestSettings_CanEditRefusesInFixedOrder(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	root, space, group, member := stR(), stS(), stG1(), stU()
	keyNotAt, notAdmin := types.SettingsReasonKeyNotAtNode, types.SettingsReasonNotNodeAdmin
	locked, belowRole := types.SettingsReasonLocked, types.SettingsReasonBelowMinRole
	lockedAtRoot, lockedAtSpace := stLockedLimitAt(root), stLockedLimitAt(space)
	cases := []stEditCase{
		{nil, stLimit, group, stDecision(keyNotAt, group, ""), true, true},
		{nil, stCeiling, member, stDecision(keyNotAt, member, ""), true, true},
		{lockedAtRoot, stLimit, space, stDecision(notAdmin, space, ""), false, false},
		{lockedAtRoot, stLimit, space, stDecision(locked, root, ""), true, false},
		{lockedAtRoot, stLimit, root, stAllowedDecision(), true, false},
		{lockedAtSpace, stLimit, space, stDecision(belowRole, space, ""), true, false},
		{nil, stLimit, space, stAllowedDecision(), true, true},
	}

	for index, test := range cases {
		world := stNew(t, test.stored)
		world.graph.EXPECT().
			Administers(gomock.Any(), gomock.Any(), gomock.Any()).
			Return(test.admin, nil).
			AnyTimes()
		world.graph.EXPECT().
			Holds(gomock.Any(), gomock.Any(), gomock.Any(), stWriter).
			Return(test.holds, nil).
			AnyTimes()

		got, err := world.engine.CanEdit(
			ctx,
			stCaller(),
			test.node,
			test.key,
			"",
			stNum(1),
		)
		require.NoError(t, err, index)
		assert.Equal(t, test.want, got, stCaseOf, index)
	}
}

// TestSettings_CanEditPassesErrorsThrough tests CanEdit's graph errors.
//
// Why this test is important:
//   - A graph outage must not read as a refusal or a permission; the caller decides
//     retry and status from the code.
//
// What it tests:
//   - Administers, Holds and Ancestors errors come back with their codes, and the
//     decision beside each is never allowed: a caller that reads the decision first
//     still refuses.
func TestSettings_CanEditPassesErrorsThrough(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	failing := []func(*mocks4Edit){
		func(m *mocks4Edit) {
			m.admin.Return(false, apperr.Unavailable("down"))
		},
		func(m *mocks4Edit) {
			m.admin.Return(true, nil)
			m.holds.Return(false, apperr.Unavailable("down"))
		},
	}

	for index, arrange := range failing {
		world := stNew(t, nil)
		arrange(&mocks4Edit{
			admin: world.graph.EXPECT().
				Administers(gomock.Any(), gomock.Any(), gomock.Any()).
				AnyTimes(),
			holds: world.graph.EXPECT().
				Holds(gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any()).
				AnyTimes(),
		})

		got, err := world.engine.CanEdit(ctx, stCaller(), stS(), stLimit, "", stNum(1))
		assert.True(t, apperr.Is(err, apperr.CodeUnavailable), "case %d: %v", index, err)
		assert.False(t, got.Allowed, stCaseOf, index)
	}

	ctrl := gomock.NewController(t)
	graph := mocks.NewMockSettingsGraph(ctrl)
	graph.EXPECT().Administers(gomock.Any(), gomock.Any(), gomock.Any()).Return(true, nil)
	graph.EXPECT().
		Ancestors(gomock.Any(), stPlaces, stS()).
		Return(nil, apperr.Timeout("slow"))

	engine := settings.New(stRegistry(t), graph, mocks.NewMockSettingsEntries(ctrl))
	got, err := engine.CanEdit(ctx, stCaller(), stS(), stLimit, "", stNum(1))
	assert.True(t, apperr.Is(err, apperr.CodeTimeout), "ancestors: %v", err)
	assert.False(t, got.Allowed, "ancestors")
}

// mocks4Edit holds the Administers and Holds expectations a failing case arranges.
type mocks4Edit struct {
	// admin is the Administers expectation.
	admin *gomock.Call
	// holds is the Holds expectation.
	holds *gomock.Call
}

// TestSettings_CanEditAdmitsAMinRoleHolder tests a role that admits its holders.
//
// Why this test is important:
//   - A writer who does not administer a node may edit the keys that admit their role
//     there, and nowhere else; asking the wrong question would widen or narrow who
//     edits.
//
// What it tests:
//   - At a space, a non-administrator holding the admitting role is allowed, Holds
//     asked once; locked at the root, LOCKED with By the root; without the role,
//     NOT_NODE_ADMIN.
//   - At the root, where the key marks no role, Holds is never asked and a
//     non-administrator is NOT_NODE_ADMIN.
func TestSettings_CanEditAdmitsAMinRoleHolder(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	cases := []struct {
		stored map[string][]types.SettingsEntry
		want   types.SettingsEditDecision
		holds  bool
	}{
		{nil, stAllowedDecision(), true},
		{stLockedLimitAt(stR()), stDecision(types.SettingsReasonLocked, stR(), ""), true},
		{nil, stDecision(types.SettingsReasonNotNodeAdmin, stS(), ""), false},
	}

	for index, test := range cases {
		world := stNew(t, test.stored)
		world.graph.EXPECT().
			Administers(gomock.Any(), stCaller(), stS()).
			Return(false, nil).
			Times(1)
		world.graph.EXPECT().
			Holds(gomock.Any(), stCaller(), stS(), stWriter).
			Return(test.holds, nil).
			Times(1)

		got, err := world.engine.CanEdit(ctx, stCaller(), stS(), stLimit, "", stNum(1))
		require.NoError(t, err, index)
		assert.Equal(t, test.want, got, stCaseOf, index)
	}

	world := stNew(t, nil)
	world.graph.EXPECT().
		Administers(gomock.Any(), stCaller(), stR()).
		Return(false, nil).
		Times(1)

	got, err := world.engine.CanEdit(ctx, stCaller(), stR(), stLimit, "", stNum(1))
	require.NoError(t, err)
	assert.Equal(t, stDecision(types.SettingsReasonNotNodeAdmin, stR(), ""), got)
}

// stLockedM1 is a store with resource m1 of stAllowed locked at the root, and the space
// restricting to m2.
func stLockedM1() map[string][]types.SettingsEntry {
	return map[string][]types.SettingsEntry{stAllowed: {
		stEntry(stR(), stM1, nil, true, stLockCommit),
		stEntry(stS(), stM2, stTrue(), false, ""),
	}}
}

// TestSettings_LockPerResourceGuaranteesIt tests that a per-resource lock on a
// qualified intersection keeps its resource in below the locking node.
//
// Why this test is important:
//   - A lock on one resource must keep it available below the locking node, or the
//     lock means nothing.
//
// What it tests:
//   - A lock-only entry at the root guarantees its resource at a space that restricts
//     without it: Resolve admits it, LockedBy the root, the omission Shadowed, no
//     Binding, the lock's commit; the set holds it without the root restricting.
func TestSettings_LockPerResourceGuaranteesIt(t *testing.T) {
	t.Parallel()

	world := stNew(t, stLockedM1())

	guaranteed := world.resolve(t, stAllowed, stM1)
	assert.True(t, guaranteed.Value.GetBoolValue())
	assert.Equal(t, stR(), guaranteed.LockedBy)
	assert.Empty(t, guaranteed.Binding)
	require.Len(t, guaranteed.Shadowed, 1)
	assert.Equal(t, stS(), guaranteed.Shadowed[0].Node)
	assert.Equal(t, []string{stLockCommit}, guaranteed.Commits)

	set, err := world.engine.ResolveSet(context.Background(), stRequest(), stAllowed)
	require.NoError(t, err)
	assert.ElementsMatch(t, []string{stM1, stM2}, keysOf(set.Members))
}

// TestSettings_CanEditKeepsALockedResource tests CanEdit below a per-resource lock.
//
// Why this test is important:
//   - A lower node's edit is where a lock is first broken; refusing it at write keeps
//     the locked resource in for everyone below.
//
// What it tests:
//   - A write that leaves the locked resource out of a list that still restricts is
//     LOCKED with By the root and the resource; adding the resource, or clearing the
//     last one, is allowed, and so is the bare entry.
//   - A node's first entry without the locked resource is LOCKED too.
func TestSettings_CanEditKeepsALockedResource(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	world := stNew(t, stLockedM1())
	world.graph.EXPECT().
		Administers(gomock.Any(), gomock.Any(), gomock.Any()).
		Return(true, nil).
		AnyTimes()

	lockedM1 := stDecision(types.SettingsReasonLocked, stR(), stM1)
	edits := []struct {
		value    *structpb.Value
		resource string
		want     types.SettingsEditDecision
	}{
		{stTrue(), stM3, lockedM1},
		{stTrue(), stM1, stAllowedDecision()},
		{nil, stM2, stAllowedDecision()},
		{nil, "", stAllowedDecision()},
	}

	for _, edit := range edits {
		got, err := world.engine.CanEdit(
			ctx, stCaller(), stS(), stAllowed, edit.resource, edit.value,
		)
		require.NoError(t, err, edit.resource)
		assert.Equal(t, edit.want, got, edit.resource)
	}

	fresh := stNew(t, map[string][]types.SettingsEntry{
		stAllowed: {stEntry(stR(), stM1, nil, true, "")},
	})
	fresh.graph.EXPECT().
		Administers(gomock.Any(), gomock.Any(), gomock.Any()).
		Return(true, nil).
		AnyTimes()

	got, err := fresh.engine.CanEdit(ctx, stCaller(), stG1(), stAllowed, stM2, stTrue())
	require.NoError(t, err)
	assert.Equal(t, lockedM1, got, "a first entry without the locked one")
}

// TestSettings_CheckValueRefusesALooserValue tests the tighten-only value check.
//
// Why this test is important:
//   - A tighten-only write the ancestors would narrow claims more than the node gets;
//     refusing it at write keeps what an editor sees equal to what applies.
//
// What it tests:
//   - Ancestor order: below "r1", "r2" and "" are refused with By the root, "r1" passes;
//     below "", any value passes; at the root, anything passes.
//   - A qualified intersection is checked per resource: a resource the root leaves out
//     is refused naming it, one it holds or one a lock guarantees passes, and the bare
//     entry passes.
//   - A key without TightenOnly always passes; a value the codec refuses is
//     CodeInvalidInput.
func TestSettings_CheckValueRefusesALooserValue(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	text := structpb.NewStringValue
	root, space, group := stR(), stS(), stG1()
	looser := types.SettingsReasonLooserThanAncestor
	allowed := stAllowedDecision()
	world := stNew(t, map[string][]types.SettingsEntry{
		stRegion: {stEntry(root, "", text("r1"), false, "")},
		stAllowed: {
			stEntry(root, stM1, stTrue(), false, ""),
			stEntry(root, stM3, nil, true, ""),
		},
	})

	checks := []struct {
		key, resource string
		node          types.SettingsNode
		value         *structpb.Value
		want          types.SettingsEditDecision
	}{
		{stRegion, "", space, text("r2"), stDecision(looser, root, "")},
		{stRegion, "", space, text(""), stDecision(looser, root, "")},
		{stRegion, "", space, text("r1"), allowed},
		{stRegion, "", root, text("r9"), allowed},
		{stAllowed, stM2, space, stTrue(), stDecision(looser, root, stM2)},
		{stAllowed, stM1, space, stTrue(), allowed},
		{stAllowed, stM3, group, stTrue(), allowed},
		{stAllowed, "", space, nil, allowed},
		{stLimit, "", space, stNum(stLimitMax), allowed},
	}

	for _, check := range checks {
		got, err := world.engine.CheckValue(
			ctx, check.node, check.key, check.resource, check.value,
		)
		require.NoError(t, err, check.key)
		assert.Equal(
			t,
			check.want,
			got,
			"%s %s %v",
			check.key,
			check.resource,
			check.value,
		)
	}

	open := stNew(t, map[string][]types.SettingsEntry{
		stRegion: {stEntry(root, "", text(""), false, "")},
	})
	got, err := open.engine.CheckValue(ctx, space, stRegion, "", text("r2"))
	require.NoError(t, err)
	assert.Equal(t, allowed, got)

	_, err = world.engine.CheckValue(ctx, space, stRegion, "", stNum(1))
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "codec: %v", err)
}

// TestSettings_CheckValueJudgesLocksAsTheFoldDoes tests that the value check and the
// resolve agree on what a lock guarantees.
//
// Why this test is important:
//   - A write the value check passes but the resolve then excludes claims a resource
//     the node never gets; the check must judge each lock exactly as the fold does.
//
// What it tests:
//   - The root restricts to m2 and m3 after a group locked m1 below it: a member's
//     write of m1 is LOOSER_THAN_ANCESTOR by the root, and the member's resolve of m1
//     is out, bound by the root.
func TestSettings_CheckValueJudgesLocksAsTheFoldDoes(t *testing.T) {
	t.Parallel()

	world := stNew(t, map[string][]types.SettingsEntry{stAllowed: {
		stEntry(stR(), stM2, stTrue(), false, ""),
		stEntry(stR(), stM3, stTrue(), false, ""),
		stEntry(stG1(), stM1, stTrue(), true, ""),
	}})

	got, err := world.engine.CheckValue(
		context.Background(), stU(), stAllowed, stM1, stTrue(),
	)
	require.NoError(t, err)
	assert.Equal(
		t, stDecision(types.SettingsReasonLooserThanAncestor, stR(), stM1), got,
	)

	resolved := world.resolve(t, stAllowed, stM1)
	assert.False(t, resolved.Value.GetBoolValue())
	assert.Contains(t, resolved.Binding, stR())
}

// TestSettings_CheckValueNarrowsByEveryOperator tests the tighten-only check on the
// strictest-lower and all operators, and over the registry default.
//
// Why this test is important:
//   - The value check folds with the key's own operator; a check that only knew the
//     ancestor order would pass a ceiling raised above its parent's, or a flag turned
//     back on below a node that turned it off.
//
// What it tests:
//   - Strictest lower: below a root ceiling of stMid, stTop is LOOSER_THAN_ANCESTOR By
//     the root and stLow passes.
//   - All: below a root that turned the flag off, true is LOOSER_THAN_ANCESTOR By the
//     root and false passes.
//   - With no ancestor entry the registry default is the base: a ceiling above it is
//     LOOSER_THAN_ANCESTOR By the zero node, one below it passes.
//   - A null is no value: writing one is a clear and passes, and an ancestor's null
//     entry is skipped, so the registry default is the base.
func TestSettings_CheckValueNarrowsByEveryOperator(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	root, zero := stR(), types.SettingsNode{Kind: "", ID: ""}
	looser := types.SettingsReasonLooserThanAncestor
	turnedOff := structpb.NewBoolValue(false)
	set := stNew(t, map[string][]types.SettingsEntry{
		stCeiling: {stEntry(root, "", stNum(stMid), false, "")},
		stFlag:    {stEntry(root, "", turnedOff, false, "")},
	})
	unset := stNew(t, nil)
	nulled := stNew(t, map[string][]types.SettingsEntry{
		stFlag: {stEntry(root, "", structpb.NewNullValue(), false, "")},
	})

	checks := []struct {
		world *stWorld
		value *structpb.Value
		key   string
		want  types.SettingsEditDecision
	}{
		{set, stNum(stTop), stCeiling, stDecision(looser, root, "")},
		{set, stNum(stLow), stCeiling, stAllowedDecision()},
		{set, stTrue(), stFlag, stDecision(looser, root, "")},
		{set, turnedOff, stFlag, stAllowedDecision()},
		{unset, stNum(stLow), stCeiling, stDecision(looser, zero, "")},
		{unset, stNum(stSeven), stCeiling, stAllowedDecision()},
		{set, structpb.NewNullValue(), stFlag, stAllowedDecision()},
		{nulled, stTrue(), stFlag, stAllowedDecision()},
	}

	for _, check := range checks {
		got, err := check.world.engine.CheckValue(ctx, stS(), check.key, "", check.value)
		require.NoError(t, err, check.key)
		assert.Equal(t, check.want, got, "%s %v", check.key, check.value)
	}
}

// TestSettings_CanEditBelowABareLock tests CanEdit on a resource-qualified default
// whose bare entry is locked.
//
// Why this test is important:
//   - A lock on the bare entry must hold at write as well as at read: if the edit check
//     looked only at the written resource, a lower node could save a value the resolver
//     then hides, and the editor would show an edit that does nothing.
//
// What it tests:
//   - Below the bare lock, a write of any resource (one with an entry, one without, or
//     the bare entry itself) is LOCKED, By the root, naming the bare entry.
//   - At the locking node the write is allowed.
//   - With a lock on m1 alone, a write of m2 is allowed and a write of m1 is LOCKED
//     naming m1; with both locks at the root, the resource's own lock is named, as the
//     walk reads it.
func TestSettings_CanEditBelowABareLock(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	bareLock := stDecision(types.SettingsReasonLocked, stR(), "")
	m1Lock := stEntry(stR(), stM1, nil, true, "")
	m1Locked := stDecision(types.SettingsReasonLocked, stR(), stM1)
	m1Only := map[string][]types.SettingsEntry{stLabel: {m1Lock}}
	bothLocks := stBareLock()

	bothLocks[stLabel] = append(bothLocks[stLabel], m1Lock)

	cases := []struct {
		stored   map[string][]types.SettingsEntry
		node     types.SettingsNode
		resource string
		want     types.SettingsEditDecision
	}{
		{stBareLock(), stS(), stM1, bareLock},
		{stBareLock(), stS(), stM3, bareLock},
		{stBareLock(), stS(), "", bareLock},
		{stBareLock(), stR(), stM1, stAllowedDecision()},
		{m1Only, stS(), stM2, stAllowedDecision()},
		{m1Only, stS(), stM1, m1Locked},
		{bothLocks, stS(), stM1, m1Locked},
	}

	for index, test := range cases {
		world := stNew(t, test.stored)
		world.graph.EXPECT().
			Administers(gomock.Any(), gomock.Any(), gomock.Any()).
			Return(true, nil).
			AnyTimes()

		got, err := world.engine.CanEdit(
			ctx, stCaller(), test.node, stLabel, test.resource, stText(stNewText),
		)
		require.NoError(t, err, index)
		assert.Equal(t, test.want, got, stCaseOf, index)
	}
}

// TestSettings_CanEditPassesTheBareReadsError tests CanEdit when the store fails on
// the read of a resource-qualified default's bare entry.
//
// Why this test is important:
//   - The bare entry is a second read; a store outage on it must not read as "no lock"
//     and let a write through.
//
// What it tests:
//   - An UNAVAILABLE error from the bare read comes back with its code, and the
//     decision beside it is not allowed.
func TestSettings_CanEditPassesTheBareReadsError(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	graph := mocks.NewMockSettingsGraph(ctrl)
	store := mocks.NewMockSettingsEntries(ctrl)

	graph.EXPECT().
		Administers(gomock.Any(), gomock.Any(), gomock.Any()).
		Return(true, nil).
		AnyTimes()
	graph.EXPECT().
		Ancestors(gomock.Any(), gomock.Any(), gomock.Any()).
		DoAndReturn(stAncestors).
		AnyTimes()
	store.EXPECT().
		At(gomock.Any(), gomock.Any(), stLabel, stM1).
		Return(nil, nil).
		AnyTimes()
	store.EXPECT().
		At(gomock.Any(), gomock.Any(), stLabel, "").
		Return(nil, apperr.New(apperr.CodeUnavailable, "store down")).
		Times(1)

	engine := settings.New(stRegistry(t), graph, store)
	got, err := engine.CanEdit(
		context.Background(), stCaller(), stS(), stLabel, stM1, stText(stNewText),
	)
	assert.True(t, apperr.Is(err, apperr.CodeUnavailable), "bare read: %v", err)
	assert.False(t, got.Allowed)
}

// TestSettings_CheckValueRefusesAValueOnABareEntry tests CheckValue on the bare entry
// of a resource-qualified default.
//
// Why this test is important:
//   - The walk never applies a bare entry's value to a resource, so a stored one would
//     look saved and change nothing; refusing it at write keeps that impossible.
//
// What it tests:
//   - A value on the bare entry is CodeInvalidInput and the decision is not allowed.
//   - A lock-only write (nil) or a clear (null) of the bare entry passes, and so does a
//     value on a resource.
func TestSettings_CheckValueRefusesAValueOnABareEntry(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	engine := stNew(t, nil).engine

	got, err := engine.CheckValue(ctx, stS(), stLabel, "", stText(stNewText))
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput), "bare value: %v", err)
	assert.False(t, got.Allowed)

	for _, write := range []struct {
		value    *structpb.Value
		resource string
	}{
		{nil, ""},
		{structpb.NewNullValue(), ""},
		{stText(stNewText), stM1},
	} {
		got, err = engine.CheckValue(ctx, stS(), stLabel, write.resource, write.value)
		require.NoError(t, err, write.resource)
		assert.Equal(t, stAllowedDecision(), got, write.resource)
	}
}

// TestSettings_CheckValueFloorsAStaleAncestor tests that the edit check judges a write
// from the registry default, as Resolve reads it.
//
// Why this test is important:
//   - A stale looser value below an unset root no longer binds on read; if the edit
//     check still folded from it, a second write of that value would pass and an
//     editor would see it allowed while every reader enforces the default.
//
// What it tests:
//   - Root unset and group g1 storing a stale looser value: writing that value at
//     member u is refused LOOSER_THAN_ANCESTOR with By the zero node (the default).
//   - A value as strict as the default passes.
//   - Once the root stores the looser value, the floor is off and the write passes.
func TestSettings_CheckValueFloorsAStaleAncestor(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	reg := stFloorRegistry(t)
	stale := stEntry(stG1(), "", stTrue(), false, "")
	looser := types.SettingsReasonLooserThanAncestor
	zero := types.SettingsNode{Kind: "", ID: ""}

	world := stNewOver(t, reg, map[string][]types.SettingsEntry{stStrict: {stale}})

	got, err := world.engine.CheckValue(ctx, stU(), stStrict, "", stTrue())
	require.NoError(t, err)
	assert.Equal(t, stDecision(looser, zero, ""), got)

	got, err = world.engine.CheckValue(
		ctx, stU(), stStrict, "", structpb.NewBoolValue(false),
	)
	require.NoError(t, err)
	assert.Equal(t, stAllowedDecision(), got)

	rooted := stNewOver(t, reg, map[string][]types.SettingsEntry{stStrict: {
		stEntry(stR(), "", stTrue(), false, ""), stale,
	}})

	got, err = rooted.engine.CheckValue(ctx, stU(), stStrict, "", stTrue())
	require.NoError(t, err)
	assert.Equal(t, stAllowedDecision(), got)
}
