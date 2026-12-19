//go:build integration

// This file verifies the CQL driver's lightweight transactions against a real single-node
// Cassandra 5 (testcontainers): Paxos semantics exist only in a real cluster.

package integration_test

import (
	"context"
	"io"
	"net"
	"strconv"
	"testing"
	"time"

	"github.com/stretchr/testify/suite"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/cql"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	testsuite "github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures/suite"
)

// casKeyspace is the keyspace the suite bootstraps.
const casKeyspace = "cas_it"

// CQLCASSuite holds a real Cassandra with one key-value table.
type CQLCASSuite struct {
	*testsuite.CassandraIntegrationSuite

	session interfaces.CQLSession
}

// TestCQLCASSuite runs the lightweight-transaction tests.
//
// Why this test is important:
//   - A conditional write is how a Cassandra-backed store refuses a stale writer; if the
//     driver misread [applied], every refused write would look applied (or the reverse).
//
// What it tests:
//   - Suite entrypoint wires CQLCASSuite into the testify runner.
func TestCQLCASSuite(t *testing.T) {
	t.Parallel()

	suite.Run(
		t,
		&CQLCASSuite{
			CassandraIntegrationSuite: new(testsuite.CassandraIntegrationSuite),
			session:                   nil,
		},
	)
}

// SetupSuite creates the keyspace and table and opens the session.
func (s *CQLCASSuite) SetupSuite() {
	s.CassandraIntegrationSuite.SetupSuite()

	ctx := context.Background()
	s.Require().NoError(s.Cassandra.Exec(ctx,
		"CREATE KEYSPACE IF NOT EXISTS "+casKeyspace+" WITH replication = {'class': "+
			"'SimpleStrategy', 'replication_factor': 1}"))
	s.Require().NoError(s.Cassandra.Exec(
		ctx,
		"CREATE TABLE IF NOT EXISTS "+casKeyspace+".kv (k text PRIMARY KEY, v int, w text)",
	))

	cfg := s.CQLConfig(casKeyspace)

	session, err := cql.NewFromConfig(ctx, &cfg, cql.Deps{})
	s.Require().NoError(err)

	s.session = session
}

// TearDownSuite closes the session, then stops the container.
func (s *CQLCASSuite) TearDownSuite() {
	if s.session != nil {
		s.session.Close()
	}

	s.CassandraIntegrationSuite.TearDownSuite()
}

// TestApplyCAS_ReportsWhetherTheConditionHeld tests ApplyCAS on inserts and updates.
//
// Why this test is important:
//   - A refused lightweight transaction returns the current row's columns; reading them
//     into fixed destinations breaks whenever the table changes, so ApplyCAS must report
//     the outcome whatever columns come back.
//
// What it tests:
//   - INSERT IF NOT EXISTS applies once, then is refused (the refusal returns every
//     column).
//   - UPDATE IF v = <current> applies; UPDATE IF v = <stale> is refused and leaves the
//     row.
func (s *CQLCASSuite) TestApplyCAS_ReportsWhetherTheConditionHeld() {
	ctx := context.Background()
	insert := "INSERT INTO kv (k, v, w) VALUES (?, ?, ?) IF NOT EXISTS"
	applied, err := s.session.Query(insert, "a", 1, "x").WithContext(ctx).ApplyCAS()
	s.Require().NoError(err)
	s.True(applied)

	applied, err = s.session.Query(insert, "a", 2, "y").WithContext(ctx).ApplyCAS()
	s.Require().NoError(err)
	s.False(applied)

	update := "UPDATE kv SET v = ? WHERE k = ? IF v = ?"

	applied, err = s.session.Query(update, 3, "a", 1).WithContext(ctx).ApplyCAS()
	s.Require().NoError(err)
	s.True(applied)

	applied, err = s.session.Query(update, 4, "a", 1).WithContext(ctx).ApplyCAS()
	s.Require().NoError(err)
	s.False(applied)

	var v int

	s.Require().True(s.session.Query("SELECT v FROM kv WHERE k = ?", "a").
		WithContext(ctx).Iter().Scan(&v))
	s.Equal(equalInputHeld, v)
}

const (
	// equalInputHeld is the expected passed to Equal in
	// TestApplyCAS_ReportsWhetherTheConditionHeld.
	equalInputHeld = 3
)

// TestSession_SurvivesRingRefresh tests that a session on a port-mapped node still
// reaches it after the driver refreshes its view of the ring.
//
// Why this test is important:
//   - A container node advertises its internal address with the native port. On a
//     ring refresh gocql replaces the contact point with that address, so with a
//     mapped port the pool targets an address nothing listens on and every query
//     fails "no hosts available in the pool". A late node-up event triggers the same
//     refresh, which made this suite fail intermittently on CI.
//
// What it tests:
//   - After the node's CQL listener restarts (the driver reconnects and refreshes
//     the ring), a write through the same session succeeds again.
func (s *CQLCASSuite) TestSession_SurvivesRingRefresh() {
	ctx := context.Background()

	s.Require().NoError(s.Cassandra.RestartNativeTransport(ctx))

	write := func() bool {
		return s.session.Query(
			"INSERT INTO "+casKeyspace+".kv (k, v) VALUES (?, ?)", "ring-refresh", 1,
		).WithContext(ctx).Exec() == nil
	}

	s.Eventually(write, seconds*time.Second, time.Second,
		"the session reaches the node again after a ring refresh")
}

// outageHold is how long TestSession_RecoversFromOutage keeps the node unreachable
// after the session has seen it fail, so the driver marks the host down and its
// control connection falls back to the contact point.
const outageHold = 5 * time.Second

// outageReconnect is the reconnect interval TestSession_RecoversFromOutage gives
// its session, so the driver retries a downed host every few seconds rather than
// at gocql's 60-second default.
const outageReconnect = 2 * time.Second

// TestSession_RecoversFromOutage tests that a pinned session reaches its node again
// after an outage long enough for the driver to give the host up.
//
// Why this test is important:
//   - A session pinned to one contact point skips the initial peer lookup, so the
//     driver knows its node only through that contact point. If an outage made the
//     driver give the host up for good, every query would fail "no hosts available"
//     long after the node was back, and only a restart of the service would recover.
//
// What it tests:
//   - With the node's CQL listener off until a write fails, then held off for
//     outageHold more, a write through a fresh pinned session (2 s reconnect
//     interval) succeeds within 20 seconds of the listener coming back. The hold
//     is the guard, not a wait: it keeps the node down past several reconnect
//     attempts, so a pass proves the driver did not give the host up, rather than
//     that the outage ended before the driver noticed it.
func (s *CQLCASSuite) TestSession_RecoversFromOutage() {
	ctx := context.Background()
	cfg := s.CQLConfig(casKeyspace)

	cfg.Cassandra.ReconnectInterval = outageReconnect

	session, err := cql.NewFromConfig(ctx, &cfg, cql.Deps{})
	s.Require().NoError(err)
	s.T().Cleanup(session.Close)

	write := func() bool {
		return session.Query(
			"INSERT INTO "+casKeyspace+".kv (k, v) VALUES (?, ?)", "outage", 1,
		).WithContext(ctx).Exec() == nil
	}

	s.Require().True(write(), "the session writes before the outage")
	s.Require().NoError(s.Cassandra.DisableNativeTransport(ctx))
	s.T().Cleanup(func() { _ = s.Cassandra.EnableNativeTransport(ctx) })
	s.Require().Eventually(func() bool { return !write() }, seconds*time.Second,
		time.Second, "writes fail while the listener is off")
	// The guard: the outage must outlast the driver's reconnect attempts.
	time.Sleep(outageHold)
	s.Require().NoError(s.Cassandra.EnableNativeTransport(ctx))
	s.Eventually(write, seconds*time.Second, time.Second,
		"the session reaches the node again after the outage")
}

// slowNodeDelay is how long the proxy in TestSession_SlowIdempotentQuerySucceeds
// holds each reply from the node: well past the driver's 50 ms speculative delay.
const slowNodeDelay = 300 * time.Millisecond

// TestSession_SlowIdempotentQuerySucceeds tests that an idempotent query on a pinned
// session succeeds when the node answers slower than the speculative delay.
//
// Why this test is important:
//   - A pinned session has one host. A speculative attempt sent after the delay finds
//     no host left, returns "no hosts available in the pool" at once, and that result
//     wins over the first attempt still in flight. Every idempotent query slower than
//     50 ms then failed, which on a loaded CI runner failed the Cassandra suites.
//
// What it tests:
//   - Through a proxy that holds every reply for slowNodeDelay, an idempotent write
//     and an idempotent read on a fresh pinned session both succeed.
func (s *CQLCASSuite) TestSession_SlowIdempotentQuerySucceeds() {
	ctx := context.Background()
	cfg := s.CQLConfig(casKeyspace)

	cfg.Cassandra.Port = s.slowProxy(slowNodeDelay)

	session, err := cql.NewFromConfig(ctx, &cfg, cql.Deps{})
	s.Require().NoError(err)
	s.T().Cleanup(session.Close)

	s.Require().NoError(session.Query(
		"INSERT INTO "+casKeyspace+".kv (k, v) VALUES (?, ?)", "slow", 1,
	).WithContext(ctx).Idempotent(true).Exec())

	var stored int

	iter := session.Query("SELECT v FROM kv WHERE k = ?", "slow").
		WithContext(ctx).Idempotent(true).Iter()
	s.True(iter.Scan(&stored))
	s.Require().NoError(iter.Close())
	s.Equal(1, stored)
}

// slowProxy listens on a loopback port and forwards each connection to the suite's
// node, holding every chunk the node sends back for delay. It returns the port; the
// listener and its connections close when the test ends.
func (s *CQLCASSuite) slowProxy(delay time.Duration) int {
	s.T().Helper()

	lis, err := new(net.ListenConfig).Listen(
		s.T().Context(), "tcp", net.JoinHostPort(s.CassandraHost, "0"),
	)
	s.Require().NoError(err)
	s.T().Cleanup(func() { _ = lis.Close() })

	target := net.JoinHostPort(s.CassandraHost, strconv.Itoa(s.CassandraPort))

	go func() {
		for {
			client, acceptErr := lis.Accept()
			if acceptErr != nil {
				return
			}

			go proxyConn(client, target, delay)
		}
	}()

	addr, ok := lis.Addr().(*net.TCPAddr)
	s.Require().True(ok)

	return addr.Port
}

// proxyConn forwards client to target unchanged and target back to client with each
// chunk held for delay, then closes both ends when either side ends.
func proxyConn(client net.Conn, target string, delay time.Duration) {
	defer func() { _ = client.Close() }()

	var dialer net.Dialer

	node, err := dialer.Dial("tcp", target)
	if err != nil {
		return
	}

	defer func() { _ = node.Close() }()

	go func() {
		_, _ = io.Copy(node, client)
		_ = node.Close()
	}()

	_, _ = io.Copy(delayedWriter{dst: client, delay: delay}, node)
}

// delayedWriter holds each chunk for delay before writing it to dst.
type delayedWriter struct {
	// dst receives every chunk.
	dst io.Writer
	// delay is how long each chunk is held.
	delay time.Duration
}

// Write sleeps for delay, then writes p to dst; a failed write is CodeUnavailable.
func (w delayedWriter) Write(p []byte) (int, error) {
	time.Sleep(w.delay)

	n, err := w.dst.Write(p)
	if err != nil {
		return n, apperr.Wrap(err, apperr.CodeUnavailable, "slow proxy write")
	}

	return n, nil
}
