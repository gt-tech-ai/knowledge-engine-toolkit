//go:build integration

package integration_test

import (
	"context"
	"time"

	analyticscassandra "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/analytics/cassandra"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
)

// healCube is the cube TestCassandra_RejectedWriteReensuresSchema drops and heals;
// its own tables, so dropping them never touches the tables the other tests share.
const healCube = "schema_heal"

// TestCassandra_RejectedWriteReensuresSchema tests that a store with EnsureSchema
// re-creates its tables after the cluster lost them, against real Cassandra.
//
// Why this test is important:
//   - A Cassandra recreated with empty storage answered the readiness query while
//     every write failed "table ... does not exist" until the pods restarted. The
//     heal rests on the driver coding that rejection CodeInvalidInput, which only a
//     real server can show.
//
// What it tests:
//   - after the cube's tables are dropped, a write fails CodeInvalidInput
//   - the next Readiness re-creates the tables and answers ready
//   - a write after that succeeds
func (s *AnalyticsCassandraSuite) TestCassandra_RejectedWriteReensuresSchema() {
	ctx := context.Background()
	grains := []types.Grain{types.GrainHour, types.GrainDay}

	store, err := analyticscassandra.New(
		s.session,
		fixtures.BuildRef(func(row *analyticscassandra.Config) {
			row.Keyspace = itKeyspace
			row.Cubes = map[string][]types.Grain{healCube: grains}
			row.BucketWidth = map[types.Grain]types.Grain{
				types.GrainHour: types.GrainDay,
				types.GrainDay:  types.GrainMonth,
			}
			row.EnsureSchema = true
		}),
	)
	s.Require().NoError(err)
	s.Require().NoError(store.Start(ctx))

	at := time.Now().UTC().Truncate(time.Hour)
	healFact := func(key string) []types.Fact {
		f := fact("org-heal", key, at, textT1, "m", 1)

		f.Cube = healCube

		return []types.Fact{f}
	}

	s.Require().NoError(store.Write(ctx, healFact("k-1")))

	for _, g := range grains {
		s.Require().NoError(s.Cassandra.Exec(
			ctx, "DROP TABLE "+itKeyspace+"."+analyticscassandra.TableName(healCube, g),
		))
	}

	err = store.Write(ctx, healFact("k-2"))
	s.Equal(apperr.CodeInvalidInput, apperr.Code(err), "%v", err)

	s.Require().NoError(store.Readiness(ctx))
	s.Require().NoError(store.Write(ctx, healFact("k-3")))
}
