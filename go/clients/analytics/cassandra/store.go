// Package cassandra is the Cassandra-protocol AnalyticsStore (Apache Cassandra or
// Amazon Keyspaces behind clients/interfaces.CQLSession).
//
// Model: one table per declared cube and grain (TableName), partition
// ((org_id, cube, bucket)) with bucket = ts truncated to the grain's bucket width,
// clustering (ts, dims_key, idempotency_key). Each fact writes one partial row
// per grain — partials map<text, blob> holding a chartspec.EncodePartial per measure —
// so a redelivered fact overwrites its own row with the same bytes: writes are
// idempotent with no lightweight transaction, no counter and no read-before-write.
// Aggregate reads the buckets of the time range a page at a time with bounded
// prefetch and applies the filter in Go (see residual.go). CQL stays in the
// dialect both backends share.
package cassandra

import (
	"context"
	"net/url"
	"regexp"
	"slices"
	"sync"
	"time"

	"golang.org/x/sync/errgroup"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/chartspec"
)

// defaultSchemaTimeout is the schema-agreement wait used when none is configured.
const defaultSchemaTimeout = 2 * time.Minute

// msgNotStarted is the CodeUnavailable message of an operation on a store with no
// open session (before Start or after Stop).
const msgNotStarted = "analytics: store is not started"

// Compile-time interface assertions.
var (
	_ interfaces.AnalyticsStore     = (*Store)(nil)
	_ interfaces.AnalyticsCompactor = (*Store)(nil)
)

// identifier is the shape a cube name must have to become part of a table name.
var identifier = regexp.MustCompile(`^[a-z][a-z0-9_]{0,40}$`)

// Config configures the store.
type Config struct {
	// Cubes declares each cube and the grains it is rolled up at.
	Cubes map[string][]types.Grain
	// BucketWidth is each grain's partition bucket, as a coarser grain.
	BucketWidth map[types.Grain]types.Grain
	// TTL is how long rows of each grain are kept (0 or absent = forever).
	TTL map[types.Grain]time.Duration
	// Keyspace qualifies the table names in SchemaCQL.
	Keyspace string
	// PageSize is the rows per read page (0 = 500).
	PageSize int
	// MaxConcurrentBuckets bounds bucket fan-out on reads and writes (0 = 8).
	MaxConcurrentBuckets int
	// SchemaPollInterval is how often AwaitActive re-reads a table's status (0 = 1 s).
	SchemaPollInterval time.Duration
	// SchemaTimeout bounds EnsureSchema, including the wait for ACTIVE (0 = 2 min).
	SchemaTimeout time.Duration
	// EnsureSchema makes Start create every declared table (CREATE TABLE IF NOT
	// EXISTS), so a fresh keyspace serves with no separate DDL step. Readiness runs
	// the same step again after a redial or a rejected write, so a cluster that lost
	// its tables gets them back without a restart.
	EnsureSchema bool
	// AwaitActive makes EnsureSchema wait until each table's status in
	// system_schema_mcs.tables is ACTIVE: Amazon Keyspaces creates tables
	// asynchronously, and a table is unusable until then.
	AwaitActive bool
}

// Store is the Cassandra-protocol AnalyticsStore.
type Store struct {
	// session is the Cassandra-protocol session (its lifecycle is the store's);
	// nil until Start when the store dials lazily.
	session interfaces.CQLSession
	// dial opens the session at Start, and again when Readiness finds it unavailable
	// (nil when New was given a session).
	dial func(ctx context.Context) (interfaces.CQLSession, error)
	// cfg is the validated configuration.
	cfg Config
	// mu guards session and schemaReady.
	mu sync.RWMutex
	// schemaReady is set once EnsureSchema has succeeded on the current session, so a
	// repeated Start or Readiness runs no DDL. A redial, Stop, or a write the server
	// rejects clears it, and the next Readiness (or Start) ensures the schema again.
	schemaReady bool
}

// New returns a store over session. A cube name that is not a lower-case
// identifier, or a declared grain that is unknown or lacks a known bucket width,
// is CodeInvalidInput.
// cfg must not be nil.
func New(session interfaces.CQLSession, cfg *Config) (*Store, error) {
	store, err := newStore(cfg)
	if err != nil {
		return nil, err
	}

	store.session = session

	return store, nil
}

// NewLazy returns a store that dials its session with dial at Start, so
// construction does no I/O; an operation before Start is CodeUnavailable. The
// config is validated as by New.
// cfg must not be nil.
func NewLazy(
	dial func(ctx context.Context) (interfaces.CQLSession, error),
	cfg *Config,
) (*Store, error) {
	store, err := newStore(cfg)
	if err != nil {
		return nil, err
	}

	store.dial = dial

	return store, nil
}

// newStore validates cfg and applies its defaults.
func newStore(cfgRef *Config) (*Store, error) {
	cfg := *cfgRef

	applyStoreDefaults(&cfg)

	for cube, grains := range cfg.Cubes {
		err := validateCube(&cfg, cube, grains)
		if err != nil {
			return nil, err
		}
	}

	return &Store{
		cfg:         cfg,
		session:     nil,
		dial:        nil,
		mu:          sync.RWMutex{},
		schemaReady: false,
	}, nil
}

// applyStoreDefaults fills every unset tuning field.
func applyStoreDefaults(cfg *Config) {
	if cfg.PageSize <= 0 {
		cfg.PageSize = scanPageSize
	}

	if cfg.MaxConcurrentBuckets <= 0 {
		cfg.MaxConcurrentBuckets = maxConcurrentBucketReads
	}

	if cfg.SchemaPollInterval <= 0 {
		cfg.SchemaPollInterval = time.Second
	}

	if cfg.SchemaTimeout <= 0 {
		cfg.SchemaTimeout = defaultSchemaTimeout
	}
}

// validateCube checks a cube's name and that each grain has a known bucket width.
func validateCube(cfg *Config, cube string, grains []types.Grain) error {
	if !identifier.MatchString(cube) {
		return apperr.New(apperr.CodeInvalidInput, "analytics: invalid cube name "+cube)
	}

	for _, grain := range grains {
		width, ok := cfg.BucketWidth[grain]
		if !ok {
			return apperr.New(
				apperr.CodeInvalidInput,
				"analytics: no bucket width for grain "+string(grain),
			)
		}

		if !chartspec.ValidGrain(grain) || !chartspec.ValidGrain(width) {
			return apperr.New(
				apperr.CodeInvalidInput,
				"analytics: unknown grain or bucket width for "+string(grain),
			)
		}
	}

	return nil
}

// TableName returns the table holding cube's rows at grain.
func TableName(cube string, grain types.Grain) string {
	return cube + "_" + string(grain)
}

// SchemaCQL returns the CREATE TABLE statement of cube at grain in keyspace.
func SchemaCQL(keyspace, cube string, grain types.Grain) (string, error) {
	if !identifier.MatchString(cube) || !identifier.MatchString(keyspace) {
		return "", apperr.New(
			apperr.CodeInvalidInput,
			"analytics: invalid keyspace or cube name",
		)
	}

	return "CREATE TABLE IF NOT EXISTS " + keyspace + "." + TableName(cube, grain) + ` (
  org_id text, cube text, bucket timestamp, ts timestamp, dims_key text,
  idempotency_key text,
  dims map<text, text>, partials map<text, blob>,
  PRIMARY KEY ((org_id, cube, bucket), ts, dims_key, idempotency_key))`, nil
}

// Start dials the session of a lazy store (once; a store built by New, or
// already started, keeps its session) and, when EnsureSchema is set, creates the
// declared tables (see ensureSchema) until that has succeeded once. A dial
// failure is returned as coded by dial; a schema failure closes a session this
// Start dialed, so a retried Start dials afresh.
func (s *Store) Start(ctx context.Context) error {
	s.mu.Lock()
	defer s.mu.Unlock()

	dialed, err := s.dialIfNeeded(ctx)
	if err != nil {
		return err
	}

	if !s.cfg.EnsureSchema || s.schemaReady || s.session == nil {
		return nil
	}

	err = s.ensureSchema(ctx, s.session)
	if err != nil {
		if dialed {
			s.session.Close()

			s.session = nil
		}

		return err
	}

	s.schemaReady = true

	return nil
}

// Stop closes the session, if one was opened, and forgets that its schema was
// ensured, so a later Start ensures it on the new session.
func (s *Store) Stop(context.Context) error {
	s.mu.Lock()
	defer s.mu.Unlock()

	if s.session != nil {
		s.session.Close()

		s.session = nil
	}

	s.schemaReady = false

	return nil
}

// readinessQuery is the cheapest statement every Cassandra-compatible endpoint
// (Cassandra, Keyspaces, ScyllaDB) answers: the coordinator's own system row.
const readinessQuery = "SELECT release_version FROM system.local"

// Liveness is a self-check with no I/O: the store holds no state that can wedge.
func (*Store) Liveness(context.Context) error { return nil }

// Readiness runs readinessQuery on the open session under ctx. Before Start (or
// after Stop) it is CodeUnavailable; a failed query is CodeUnavailable too, so a
// probe never surfaces a driver error's hosts or credentials as anything else.
//
// A lazy store heals here: when the query fails CodeUnavailable (the driver's "no
// hosts available in the pool"), the session is redialed and the query run once more
// on the fresh session (reprobe). A session whose every host went away keeps the
// addresses it resolved at dial, so when the cluster returns at a new address (a
// restarted Cassandra pod) only a fresh dial reaches it.
//
// With EnsureSchema set, a probe that passes also ensures the declared tables when the
// current session has not ensured them yet (see reensureSchema): a cluster that came
// back with empty storage answers system.local but has none of the cube tables, so the
// store stays not ready until they exist again.
func (s *Store) Readiness(ctx context.Context) error {
	session, err := s.sess()
	if err != nil {
		return err
	}

	err = probe(ctx, session)
	if err != nil && s.dial != nil && apperr.Code(err) == apperr.CodeUnavailable {
		err = s.reprobe(ctx, session, err)
	}

	if err == nil {
		err = s.reensureSchema(ctx)
	}

	if err != nil {
		return apperr.Wrap(err, apperr.CodeUnavailable, "analytics: store is not ready")
	}

	return nil
}

// probe runs readinessQuery on session under ctx.
func probe(ctx context.Context, session interfaces.CQLSession) error {
	return session.Query(readinessQuery).WithContext(ctx).Idempotent(true).Exec()
}

// Write upserts one partial row per fact per declared grain of its cube, with
// bounded concurrency. A fact for an undeclared cube, without an org or with an
// empty idempotency key (reserved for compacted rows), with a schema version
// other than FactSchemaVersion (0, an in-process fact, is accepted), or with a
// non-finite measure, is CodeInvalidInput.
//
// An INSERT the server rejects (CodeInvalidInput from the session: the store builds
// every INSERT from its own declared tables, so a rejection means a table is gone or
// changed) marks the schema unensured, so with EnsureSchema the next Readiness
// re-creates the tables and reports not ready until they exist.
func (s *Store) Write(ctx context.Context, facts []types.Fact) error {
	session, err := s.sess()
	if err != nil {
		return err
	}

	var jobs []writeJob

	for i := range facts {
		factJobs, err := s.jobsForFact(&facts[i])
		if err != nil {
			return err
		}

		jobs = append(jobs, factJobs...)
	}

	group, gctx := errgroup.WithContext(ctx)
	group.SetLimit(s.cfg.MaxConcurrentBuckets)

	for _, j := range jobs {
		group.Go(
			func() error { return s.insert(gctx, session, &j.fact, j.grain, j.partials) },
		)
	}

	writeErr := group.Wait()
	if apperr.Code(writeErr) == apperr.CodeInvalidInput {
		s.forgetSchema(session)
	}

	return writeErr
}

// writeJob is one fact's insert at one grain.
type writeJob struct {
	// partials are the fact's encoded measures, shared across its grains.
	partials map[string][]byte

	// grain is the rollup table's grain.
	grain types.Grain

	// fact is the fact to insert.
	fact types.Fact
}

// validateFact requires the identity fields and a known schema version.
func validateFact(fact *types.Fact) error {
	if fact.OrgID == "" || fact.IdempotencyKey == "" {
		return apperr.New(
			apperr.CodeInvalidInput,
			"analytics: a fact needs an org_id and an idempotency_key",
		)
	}

	if fact.Schema != 0 && fact.Schema != types.FactSchemaVersion {
		return apperr.New(
			apperr.CodeInvalidInput,
			"analytics: unknown fact schema version",
		)
	}

	return nil
}

// encodeMeasures encodes each measure as a partial.
func encodeMeasures(measures map[string]float64) (map[string][]byte, error) {
	partials := make(map[string][]byte, len(measures))

	for name, v := range measures {
		p, err := chartspec.NewPartial(v)
		if err != nil {
			return nil, err
		}

		partials[name] = chartspec.EncodePartial(p)
	}

	return partials, nil
}

// DimsKey renders dims canonically (sorted, URL-escaped key=value pairs): the
// clustering key that groups rows with identical dimensions.
func DimsKey(dims map[string]string) string {
	values := url.Values{}
	for k, v := range dims {
		values.Set(k, v)
	}

	return values.Encode()
}

// Aggregate opens a page-at-a-time stream over the buckets of q.TimeRange. The
// table is q.Grain's (the cube's coarsest grain when unset). The read starts at the
// start of the grain bucket the range (or a pushed-down ts clause) begins in, so a
// bucket the window only partly covers is counted whole. An undeclared cube or
// grain, a missing org, an open-ended time range, or a resume token issued for a
// different query is CodeInvalidInput; a store not yet started is CodeUnavailable.
// q must not be nil.
func (s *Store) Aggregate(
	ctx context.Context,
	qRef *types.AggregateQuery,
) (interfaces.RowStream, error) {
	aggregateQuery := *qRef

	grain, err := s.queryGrain(&aggregateQuery)
	if err != nil {
		return nil, err
	}

	width := s.cfg.BucketWidth[grain]
	laterTime, instant := pushdown(
		aggregateQuery.Filter,
		aggregateQuery.TimeRange.From.UTC(),
		aggregateQuery.TimeRange.To.UTC(),
	)
	// A row is stamped at its grain bucket's start, so the read starts at the bucket
	// lo falls in: a window starting mid-bucket counts that bucket rather than losing it.
	laterTime = chartspec.Truncate(laterTime, grain)

	buckets := bucketsBetween(laterTime, instant, width)

	fingerprint, err := queryFingerprint(&aggregateQuery)
	if err != nil {
		return nil, err
	}

	var resume *resumeToken

	if len(aggregateQuery.ResumeToken) > 0 {
		resume, err = decodeToken(aggregateQuery.ResumeToken, fingerprint)
		if err != nil {
			return nil, err
		}
	}

	session, err := s.sess()
	if err != nil {
		return nil, err
	}

	plan := &readPlan{
		session:     session,
		fingerprint: fingerprint,
		table:       TableName(aggregateQuery.Cube, grain),
		org:         aggregateQuery.OrgID,
		cube:        aggregateQuery.Cube,
		lo:          laterTime,
		hi:          instant,
		pageSize:    s.cfg.PageSize,
		groupBy:     aggregateQuery.GroupBy,
		measures:    measureNames(aggregateQuery.Measures),
		keep:        compileResidual(aggregateQuery.Filter),
	}

	return newStream(ctx, plan, buckets, resume, s.cfg.MaxConcurrentBuckets), nil
}

// jobsForFact validates a fact and expands it to one job per declared grain.
func (s *Store) jobsForFact(fact *types.Fact) ([]writeJob, error) {
	grains, ok := s.cfg.Cubes[fact.Cube]
	if !ok {
		return nil, apperr.New(
			apperr.CodeInvalidInput,
			"analytics: undeclared cube "+fact.Cube,
		)
	}

	err := validateFact(fact)
	if err != nil {
		return nil, err
	}

	partials, err := encodeMeasures(fact.Measures)
	if err != nil {
		return nil, err
	}

	jobs := make([]writeJob, 0, len(grains))
	for _, grain := range grains {
		jobs = append(jobs, writeJob{partials: partials, fact: *fact, grain: grain})
	}

	return jobs, nil
}

// dialIfNeeded opens a session when the store has none and a dialer; the caller holds mu.
func (s *Store) dialIfNeeded(ctx context.Context) (bool, error) {
	if s.session != nil || s.dial == nil {
		return false, nil
	}

	session, err := s.dial(ctx)
	if err != nil {
		return false, err
	}

	s.session = session

	return true, nil
}

// queryGrain resolves the query's grain (the cube's coarsest when unset) and rejects
// an undeclared cube or grain, a missing org or an unbounded window.
func (s *Store) queryGrain(aggregateQuery *types.AggregateQuery) (types.Grain, error) {
	grains, ok := s.cfg.Cubes[aggregateQuery.Cube]
	if !ok {
		return "", apperr.New(
			apperr.CodeInvalidInput,
			"analytics: undeclared cube "+aggregateQuery.Cube,
		)
	}

	grain := aggregateQuery.Grain
	if grain == "" && len(grains) > 0 {
		grain = coarsest(grains)
	}

	if !slices.Contains(grains, grain) {
		return "", apperr.New(
			apperr.CodeInvalidInput,
			"analytics: cube "+aggregateQuery.Cube+" has no grain "+string(grain),
		)
	}

	if aggregateQuery.OrgID == "" || !boundedWindow(aggregateQuery.TimeRange) {
		return "", apperr.New(
			apperr.CodeInvalidInput,
			"analytics: a query needs an org_id and a bounded time range",
		)
	}

	return grain, nil
}

// boundedWindow reports whether both bounds are set and in order.
func boundedWindow(tr types.TimeRange) bool {
	return !tr.From.IsZero() && !tr.To.IsZero() && tr.From.Before(tr.To)
}

// bucketsBetween lists the partition buckets covering [lo, hi).
func bucketsBetween(lo, hi time.Time, width types.Grain) []time.Time {
	var buckets []time.Time

	for b := chartspec.Truncate(lo, width); b.Before(hi); b = chartspec.Next(b, width) {
		buckets = append(buckets, b)
	}

	return buckets
}

// reprobe redials a lazy store whose probe found stale unavailable and probes the
// fresh session. When the dial fails it returns cause, the probe's own failure, and
// the store keeps stale, so the next probe tries again.
func (s *Store) reprobe(
	ctx context.Context, stale interfaces.CQLSession, cause error,
) error {
	fresh, err := s.redial(ctx, stale)
	if err != nil {
		return cause
	}

	return probe(ctx, fresh)
}

// redial replaces stale, the store's session, with a newly dialed one and closes
// stale. The fresh session has not ensured the schema (a cluster that came back with
// empty storage has no tables), so the next schema check re-runs it. A session another
// probe already replaced is returned as is; after Stop it is CodeUnavailable; a failed
// dial leaves stale in place.
func (s *Store) redial(
	ctx context.Context, stale interfaces.CQLSession,
) (interfaces.CQLSession, error) {
	s.mu.Lock()
	defer s.mu.Unlock()

	switch {
	case s.session == nil:
		return nil, apperr.New(apperr.CodeUnavailable, msgNotStarted)
	case s.session != stale:
		return s.session, nil
	}

	fresh, err := s.dial(ctx)
	if err != nil {
		return nil, err
	}

	stale.Close()

	s.session = fresh
	s.schemaReady = false

	return fresh, nil
}

// reensureSchema runs the schema step Start runs (ensureSchema: CREATE TABLE IF NOT
// EXISTS per declared table, then the ACTIVE wait with AwaitActive) on the current
// session when EnsureSchema is set and that session has not ensured it — after a
// redial, or after the server rejected a write. Its failure is returned as coded by
// ensureSchema and leaves the schema unensured, so the next probe tries again.
// Without EnsureSchema it is nil with no I/O.
func (s *Store) reensureSchema(ctx context.Context) error {
	if !s.cfg.EnsureSchema {
		return nil
	}

	s.mu.RLock()

	session, ready := s.session, s.schemaReady

	s.mu.RUnlock()

	switch {
	case ready:
		return nil
	case session == nil:
		return apperr.New(apperr.CodeUnavailable, msgNotStarted)
	}

	err := s.ensureSchema(ctx, session)
	if err != nil {
		return err
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	if s.session == session {
		s.schemaReady = true
	}

	return nil
}

// forgetSchema marks the schema of session unensured when session is still the
// store's, so the next Readiness ensures it again.
func (s *Store) forgetSchema(session interfaces.CQLSession) {
	s.mu.Lock()
	defer s.mu.Unlock()

	if s.session == session {
		s.schemaReady = false
	}
}

// sess returns the open session; before Start (or after Stop) it is CodeUnavailable.
func (s *Store) sess() (interfaces.CQLSession, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()

	if s.session == nil {
		return nil, apperr.New(apperr.CodeUnavailable, msgNotStarted)
	}

	return s.session, nil
}

// insert writes one fact's partial row into grain's table.
func (s *Store) insert(
	ctx context.Context,
	session interfaces.CQLSession,
	fact *types.Fact,
	grain types.Grain,
	partials map[string][]byte,
) error {
	stmt := "INSERT INTO " + TableName(fact.Cube, grain) +
		" (org_id, cube, bucket, ts, dims_key, idempotency_key, dims, partials)" +
		" VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
	args := []any{
		fact.OrgID,
		fact.Cube,
		chartspec.Truncate(fact.TS, s.cfg.BucketWidth[grain]),
		chartspec.Truncate(fact.TS, grain),
		DimsKey(fact.Dims),
		fact.IdempotencyKey,
		fact.Dims,
		partials,
	}

	if ttl := s.cfg.TTL[grain]; ttl > 0 {
		stmt += " USING TTL ?"

		args = append(args, int(ttl/time.Second))
	}

	return session.Query(stmt, args...).WithContext(ctx).Idempotent(true).Exec()
}

// coarsest returns the coarsest of grains (month > day > hour > minute).
func coarsest(grains []types.Grain) types.Grain {
	order := []types.Grain{
		types.GrainMonth,
		types.GrainDay,
		types.GrainHour,
		types.GrainMinute,
	}
	for _, g := range order {
		if slices.Contains(grains, g) {
			return g
		}
	}

	return grains[0]
}

// measureNames returns the distinct measure names q computes.
func measureNames(measures []types.MeasureRef) []string {
	var out []string

	for _, m := range measures {
		if !slices.Contains(out, m.Name) {
			out = append(out, m.Name)
		}
	}

	return out
}
