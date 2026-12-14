package unit_test

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/analytics"
	analyticscassandra "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/analytics/cassandra"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/client"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/cql"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/decorate"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

// schemaTables returns the tables the schema tests' catalog declares, in creation order.
func schemaTables() []string { return []string{textGenaiCallsDay, "genai_calls_hour"} }

// newSchemaStore builds a store over session that ensures the genai_calls cube's
// hour and day tables in keyspace "analytics" at Start, polling every millisecond.
func newSchemaStore(
	t *testing.T,
	session *mocks.MockCQLSession,
	awaitActive bool,
	timeout time.Duration,
) *analyticscassandra.Store {
	t.Helper()

	store, err := analyticscassandra.New(
		session,
		fixtures.BuildRef(func(row *analyticscassandra.Config) {
			row.Keyspace = textAnalytics
			row.Cubes = map[string][]types.Grain{
				textGenaiCalls: {types.GrainHour, types.GrainDay},
			}
			row.BucketWidth = map[types.Grain]types.Grain{
				types.GrainHour: types.GrainDay, types.GrainDay: types.GrainMonth,
			}
			row.EnsureSchema = true
			row.AwaitActive = awaitActive
			row.SchemaPollInterval = time.Millisecond
			row.SchemaTimeout = timeout
		}),
	)
	require.NoError(t, err)

	return store
}

// expectCreate expects the CREATE TABLE IF NOT EXISTS of table to run once.
func expectCreate(ctrl *gomock.Controller, session *mocks.MockCQLSession, table string) {
	expectCreateResult(ctrl, session, table, nil)
}

// expectCreateResult expects the CREATE TABLE IF NOT EXISTS of table to run once,
// answering err.
func expectCreateResult(
	ctrl *gomock.Controller, session *mocks.MockCQLSession, table string, err error,
) {
	query := mocks.NewMockCQLQuery(ctrl)
	session.EXPECT().
		Query(gomock.Cond(func(stmt any) bool {
			s := stdx.As[string](stmt)

			return strings.HasPrefix(
				s,
				"CREATE TABLE IF NOT EXISTS analytics."+table+" (",
			)
		})).
		Return(query)
	query.EXPECT().WithContext(gomock.Any()).Return(query)
	query.EXPECT().Exec().Return(err)
}

// expectStatus expects one read of table's status from system_schema_mcs.tables,
// answering status.
func expectStatus(
	tb testing.TB,
	ctrl *gomock.Controller,
	session *mocks.MockCQLSession,
	table, status string,
) *gomock.Call {
	tb.Helper()

	return statusCalls(tb, ctrl, session, table, status)[0]
}

// expectStatusRepeatedly is expectStatus for any number of reads.
func expectStatusRepeatedly(
	tb testing.TB,
	ctrl *gomock.Controller,
	session *mocks.MockCQLSession,
	table, status string,
) {
	tb.Helper()

	for _, c := range statusCalls(tb, ctrl, session, table, status) {
		c.AnyTimes()
	}
}

// statusCalls sets up the calls of one status read; the first is the Query.
func statusCalls(
	tb testing.TB,
	ctrl *gomock.Controller,
	session *mocks.MockCQLSession,
	table, status string,
) []*gomock.Call {
	tb.Helper()

	query := mocks.NewMockCQLQuery(ctrl)
	iter := mocks.NewMockCQLIter(ctrl)
	call := session.EXPECT().
		Query(gomock.Cond(func(stmt any) bool {
			s := stdx.As[string](stmt)

			return strings.Contains(s, "FROM system_schema_mcs.tables")
		}), textAnalytics, table).
		Return(query)

	return []*gomock.Call{
		call,
		query.EXPECT().WithContext(gomock.Any()).Return(query),
		query.EXPECT().Idempotent(true).Return(query),
		query.EXPECT().Iter().Return(iter),
		iter.EXPECT().Scan(gomock.Any()).DoAndReturn(func(dest ...any) bool {
			*asType[*string](tb, dest[0]) = status

			return true
		}),
		iter.EXPECT().Close().Return(nil),
	}
}

// TestCassandraStore_EnsureSchemaCreatesEveryDeclaredTable tests that Start creates
// one table per declared cube and grain when EnsureSchema is set.
//
// Why this test is important:
//   - A missing table fails every write and read of its grain; creating them at
//     Start lets a fresh keyspace serve with no manual DDL step
//
// What it tests:
//   - Start runs CREATE TABLE IF NOT EXISTS once per table, in a stable order
//   - with AwaitActive off it reads no table status
//   - a second Start runs no DDL again
func TestCassandraStore_EnsureSchemaCreatesEveryDeclaredTable(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	session := mocks.NewMockCQLSession(ctrl)
	store := newSchemaStore(t, session, false, 0)

	for _, table := range schemaTables() {
		expectCreate(ctrl, session, table)
	}

	require.NoError(t, store.Start(context.Background()))
	require.NoError(t, store.Start(context.Background()))
}

// TestCassandraStore_EnsureSchemaWaitsForKeyspacesActive tests that Start waits for
// each created table to report ACTIVE when AwaitActive is set.
//
// Why this test is important:
//   - Amazon Keyspaces creates tables asynchronously: a write issued before the
//     table is ACTIVE fails, so serving must wait for it
//
// What it tests:
//   - a table answering CREATING is polled again until it answers ACTIVE
//   - Start returns nil once every table is ACTIVE
func TestCassandraStore_EnsureSchemaWaitsForKeyspacesActive(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	session := mocks.NewMockCQLSession(ctrl)
	store := newSchemaStore(t, session, true, time.Minute)

	for _, table := range schemaTables() {
		expectCreate(ctrl, session, table)
	}

	gomock.InOrder(
		expectStatus(t, ctrl, session, textGenaiCallsDay, "CREATING"),
		expectStatus(t, ctrl, session, textGenaiCallsDay, textActive),
	)
	expectStatus(t, ctrl, session, "genai_calls_hour", textActive)

	require.NoError(t, store.Start(context.Background()))
}

// TestNewFromConfig_EnsureSchemaAwaitsActiveOnKeyspaces tests that the factory
// passes EnsureSchema through and waits for ACTIVE only on Amazon Keyspaces.
//
// Why this test is important:
//   - Keyspaces creates tables asynchronously while Apache Cassandra creates them
//     synchronously: the wait must follow the session kind, not a second flag an
//     operator could set inconsistently
//
// What it tests:
//   - with the keyspaces session kind, Start creates each table and reads its status
//   - with the cassandra session kind, Start creates each table and reads no status
//   - with EnsureSchema off, Start runs no DDL
func TestNewFromConfig_EnsureSchemaAwaitsActiveOnKeyspaces(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	build := func(session *mocks.MockCQLSession, kind client.Kind, ensure bool) error {
		cfg := analytics.DefaultConfig()

		cfg.Kind = analytics.KindCassandra
		cfg.CQL.Kind = kind
		cfg.CQL.Keyspace = textAnalytics
		cfg.Cubes = map[string][]types.Grain{
			textGenaiCalls: {types.GrainHour, types.GrainDay},
		}
		cfg.EnsureSchema = ensure

		store, err := analytics.NewFromConfig(ctx, &cfg, analytics.Deps{
			Dial: func(context.Context, cql.Config) (interfaces.CQLSession, error) {
				return session, nil
			},
			Decorations: decorate.Decorations{},
		})
		require.NoError(t, err)

		return store.Start(ctx)
	}

	ctrl := gomock.NewController(t)
	keyspaces := mocks.NewMockCQLSession(ctrl)

	for _, table := range schemaTables() {
		expectCreate(ctrl, keyspaces, table)
		expectStatus(t, ctrl, keyspaces, table, textActive)
	}

	require.NoError(t, build(keyspaces, cql.KindKeyspaces, true))

	plain := mocks.NewMockCQLSession(ctrl)
	for _, table := range schemaTables() {
		expectCreate(ctrl, plain, table)
	}

	require.NoError(t, build(plain, cql.KindCassandra, true))

	require.NoError(t, build(mocks.NewMockCQLSession(ctrl), cql.KindCassandra, false))
}

// TestCassandraStore_EnsureSchemaTimesOutUnavailable tests that a table that never
// becomes ACTIVE fails Start once the schema timeout passes.
//
// Why this test is important:
//   - An unbounded wait would hang the process at boot instead of failing its
//     readiness, hiding a stuck table from the operator
//
// What it tests:
//   - a table that keeps answering CREATING makes Start return CodeUnavailable
//     within the schema timeout
func TestCassandraStore_EnsureSchemaTimesOutUnavailable(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	session := mocks.NewMockCQLSession(ctrl)
	store := newSchemaStore(t, session, true, 20*time.Millisecond)

	for _, table := range schemaTables() {
		expectCreate(ctrl, session, table)
	}

	expectStatusRepeatedly(t, ctrl, session, textGenaiCallsDay, "CREATING")

	err := store.Start(context.Background())
	assert.Equal(t, apperr.CodeUnavailable, apperr.Code(err))
}

// startLazySchemaStore starts a lazy store that ensures the genai_calls cube's hour
// and day tables in keyspace "analytics"; its dials return sessions in order and fail
// the test past the last one. The caller expects the first session's schema step (the
// one Start runs) before calling it.
func startLazySchemaStore(
	t *testing.T,
	awaitActive bool,
	sessions ...*mocks.MockCQLSession,
) *analyticscassandra.Store {
	t.Helper()

	dials := 0
	store, err := analyticscassandra.NewLazy(
		func(context.Context) (interfaces.CQLSession, error) {
			require.Less(t, dials, len(sessions), "unexpected dial")

			next := sessions[dials]
			dials++

			return next, nil
		},
		fixtures.BuildRef(func(row *analyticscassandra.Config) {
			row.Keyspace = textAnalytics
			row.Cubes = map[string][]types.Grain{
				textGenaiCalls: {types.GrainHour, types.GrainDay},
			}
			row.BucketWidth = map[types.Grain]types.Grain{
				types.GrainHour: types.GrainDay, types.GrainDay: types.GrainMonth,
			}
			row.EnsureSchema = true
			row.AwaitActive = awaitActive
			row.SchemaPollInterval = time.Millisecond
			row.SchemaTimeout = time.Minute
		}),
	)
	require.NoError(t, err)
	require.NoError(t, store.Start(t.Context()))

	return store
}

// expectCreates expects one CREATE per declared table on session.
func expectCreates(ctrl *gomock.Controller, session *mocks.MockCQLSession) {
	for _, table := range schemaTables() {
		expectCreate(ctrl, session, table)
	}
}

// expectActive expects one status read per declared table on session, answering
// ACTIVE.
func expectActive(t *testing.T, ctrl *gomock.Controller, session *mocks.MockCQLSession) {
	t.Helper()

	for _, table := range schemaTables() {
		expectStatus(t, ctrl, session, table, textActive)
	}
}

// TestCassandraStore_ReadinessReensuresSchemaAfterRedial tests that a store with
// EnsureSchema re-creates its tables on the session a readiness redial opened.
//
// Why this test is important:
//   - A Cassandra pod recreated with empty storage comes back at a new address and
//     without the cube tables. The readiness redial reached it and reported ready, yet
//     every write failed "table genai_calls_day does not exist" until the pod
//     restarted, because only Start ran the schema step.
//
// What it tests:
//   - after a redial, Readiness creates every declared table on the fresh session
//     before it answers ready, and the next probe runs no DDL
//   - with AwaitActive (Amazon Keyspaces) it also waits for each table to be ACTIVE
//   - a failed CREATE keeps the store unready with CodeUnavailable, and the next probe
//     creates the tables again
func TestCassandraStore_ReadinessReensuresSchemaAfterRedial(t *testing.T) {
	t.Parallel()

	lost := apperr.New(apperr.CodeUnavailable, "no hosts available in the pool")
	noWait := func(*testing.T, *gomock.Controller, *mocks.MockCQLSession) {}

	for _, testCase := range []struct {
		expectWait  func(*testing.T, *gomock.Controller, *mocks.MockCQLSession)
		name        string
		awaitActive bool
	}{
		{name: "cassandra", awaitActive: false, expectWait: noWait},
		{name: "keyspaces waits for ACTIVE", awaitActive: true, expectWait: expectActive},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			t.Parallel()

			testCassandraStoreReensuresAfterRedial(
				t, lost, testCase.awaitActive, testCase.expectWait,
			)
		})
	}

	t.Run("a failed CREATE stays unready and retries", func(t *testing.T) {
		t.Parallel()

		ctrl := gomock.NewController(t)
		stale, fresh := mocks.NewMockCQLSession(ctrl), mocks.NewMockCQLSession(ctrl)
		expectCreates(ctrl, stale)

		store := startLazySchemaStore(t, false, stale, fresh)

		expectProbe(ctrl, stale, lost)
		stale.EXPECT().Close()
		expectProbe(ctrl, fresh, nil)
		expectCreateResult(
			ctrl, fresh, textGenaiCallsDay,
			apperr.New(apperr.CodeInvalidInput, "keyspace analytics does not exist"),
		)

		err := store.Readiness(t.Context())
		assert.Equal(t, apperr.CodeUnavailable, apperr.Code(err))

		expectProbe(ctrl, fresh, nil)
		expectCreates(ctrl, fresh)

		require.NoError(t, store.Readiness(t.Context()))
	})
}

// testCassandraStoreReensuresAfterRedial continues
// TestCassandraStore_ReadinessReensuresSchemaAfterRedial for one backend: the probe on
// the started session fails lost, and the redialed session must get every table (and
// expectWait's ACTIVE reads) before Readiness answers ready; the next probe runs no DDL.
func testCassandraStoreReensuresAfterRedial(
	t *testing.T,
	lost error,
	awaitActive bool,
	expectWait func(*testing.T, *gomock.Controller, *mocks.MockCQLSession),
) {
	t.Helper()

	ctrl := gomock.NewController(t)
	stale, fresh := mocks.NewMockCQLSession(ctrl), mocks.NewMockCQLSession(ctrl)

	expectCreates(ctrl, stale)
	expectWait(t, ctrl, stale)

	store := startLazySchemaStore(t, awaitActive, stale, fresh)

	expectProbe(ctrl, stale, lost)
	stale.EXPECT().Close()
	expectProbe(ctrl, fresh, nil)
	expectCreates(ctrl, fresh)
	expectWait(t, ctrl, fresh)
	expectProbe(ctrl, fresh, nil)

	require.NoError(t, store.Readiness(t.Context()))
	require.NoError(t, store.Readiness(t.Context()), "the schema is not re-run")
}

// TestCassandraStore_RejectedWriteReensuresSchema tests that a write the server
// rejects makes the next readiness probe re-create the declared tables.
//
// Why this test is important:
//   - A cluster that loses its tables but keeps its address never triggers a redial;
//     the server rejecting the store's own INSERT (CodeInvalidInput: its table is
//     gone) is the signal that the schema the store declared no longer exists.
//
// What it tests:
//   - after a CodeInvalidInput write failure, Readiness creates every table again and
//     answers ready
//   - a write that fails any other way (a timeout) runs no DDL on the next probe
func TestCassandraStore_RejectedWriteReensuresSchema(t *testing.T) {
	t.Parallel()

	for _, testCase := range []struct {
		writeErr error
		name     string
		ensures  bool
	}{
		{
			name: "rejected",
			writeErr: apperr.New(
				apperr.CodeInvalidInput, "table genai_calls_day does not exist",
			),
			ensures: true,
		},
		{
			name:     "timed out",
			writeErr: apperr.New(apperr.CodeTimeout, "write timeout"),
			ensures:  false,
		},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			t.Parallel()

			ctrl := gomock.NewController(t)
			session := mocks.NewMockCQLSession(ctrl)
			store := newSchemaStore(t, session, false, 0)

			expectCreates(ctrl, session)
			require.NoError(t, store.Start(t.Context()))

			expectRejectedInserts(ctrl, session, testCase.writeErr)

			err := store.Write(t.Context(), []types.Fact{{
				Cube:           textGenaiCalls,
				OrgID:          textOrg1,
				TS:             day(time.October, 1),
				Dims:           map[string]string{},
				Measures:       map[string]float64{textTokensIn: 1},
				IdempotencyKey: "k-rejected",
				Schema:         0,
			}})
			assert.Equal(t, apperr.Code(testCase.writeErr), apperr.Code(err))

			expectProbe(ctrl, session, nil)

			if testCase.ensures {
				expectCreates(ctrl, session)
			}

			require.NoError(t, store.Readiness(t.Context()))
		})
	}
}

// expectRejectedInserts expects the hour and day INSERTs of one fact, each failing
// with err (the second may be skipped once the first has failed).
func expectRejectedInserts(
	ctrl *gomock.Controller, session *mocks.MockCQLSession, err error,
) {
	query := mocks.NewMockCQLQuery(ctrl)
	insert := gomock.Cond(func(stmt any) bool {
		return strings.HasPrefix(stdx.As[string](stmt), "INSERT INTO ")
	})

	session.EXPECT().
		Query(insert, gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any(),
			gomock.Any(), gomock.Any(), gomock.Any(), gomock.Any()).
		Return(query).MinTimes(1).MaxTimes(len(schemaTables()))
	query.EXPECT().WithContext(gomock.Any()).Return(query).AnyTimes()
	query.EXPECT().Idempotent(true).Return(query).AnyTimes()
	query.EXPECT().Exec().Return(err).MinTimes(1).MaxTimes(len(schemaTables()))
}

const (
	// textActive is the literal "ACTIVE".
	textActive = "ACTIVE"
)
