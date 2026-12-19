// Package cassandra is the self-managed Apache Cassandra kind of clients/cql (local
// Compose, dev): a token-aware, DC-aware host policy, optional password auth and TLS,
// and speculative execution on idempotent reads (off for a session pinned to one
// contact point, which has no other host to send it to). Cluster builds the configuration
// without dialing; New dials it through clients/cql/driver.
package cassandra

import (
	"crypto/tls"
	"net"
	"time"

	"github.com/gocql/gocql"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/cql/driver"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
)

// speculativeDelay is when a speculative retry of an idempotent read is sent to
// another replica.
const speculativeDelay = 50 * time.Millisecond

// New dials a session on the cluster cfg describes, with speculative execution on
// its idempotent reads when the driver can route them to another host (see
// speculation). An invalid cfg is CodeInvalidInput; a failed dial is CodeUnavailable.
func New(cfg *Config) (interfaces.CQLSession, error) {
	cluster, err := Cluster(cfg)
	if err != nil {
		return nil, err
	}

	return driver.Dial(cluster, speculation(cfg))
}

// speculation is the speculative execution policy for cfg: one extra attempt after
// speculativeDelay on a discovered ring, none on a pinned session. A pinned session
// has a single host, so the extra attempt finds no host left; gocql then returns
// "no hosts available in the pool" from that attempt at once, and that result wins
// over the first attempt still in flight, failing every idempotent query slower than
// the delay.
func speculation(cfg *Config) gocql.SpeculativeExecutionPolicy {
	if cfg.DisableHostDiscovery {
		return nil
	}

	return &gocql.SimpleSpeculativeExecution{
		NumAttempts:  1,
		TimeoutDelay: speculativeDelay,
	}
}

// Config is the self-managed Cassandra connection configuration.
type Config struct {
	// LocalDC is the local datacenter the DC-aware policy prefers.
	LocalDC string
	// Keyspace is the keyspace sessions use.
	Keyspace string
	// Consistency is the default consistency level name (e.g. LOCAL_QUORUM).
	Consistency string
	// Username enables password auth when non-empty.
	Username string
	// Password is the password-auth secret.
	Password string
	// Hosts are the contact points.
	Hosts []string
	// Timeout bounds each request.
	Timeout time.Duration
	// ConnectTimeout bounds each connection attempt.
	ConnectTimeout time.Duration
	// Port is the native-protocol port.
	Port int
	// PageSize is the default page size of a query.
	PageSize int
	// NumConns is the number of connections per host.
	NumConns int
	// TLS enables TLS with host verification.
	TLS bool
	// DisableHostDiscovery keeps the driver on the one configured contact point, which
	// must be an IP literal, instead of the node addresses the cluster advertises: it
	// skips the initial peer lookup and translates every address the cluster reports
	// later to the contact point and Port. It is for a cluster reached through a
	// proxy, tunnel or port mapping whose advertised addresses are unreachable. A
	// pinned session sends no speculative attempts: it has no second host.
	DisableHostDiscovery bool
	// ReconnectInterval is how often the driver retries hosts it marked down; zero
	// keeps the driver default.
	ReconnectInterval time.Duration
}

// Cluster returns the cluster configuration for cfg, without dialing; a zero port or
// timeout keeps the driver's default. An empty host list or an unknown
// consistency is CodeInvalidInput.
func Cluster(cfg *Config) (*gocql.ClusterConfig, error) {
	if len(cfg.Hosts) == 0 {
		return nil, apperr.New(
			apperr.CodeInvalidInput,
			"cassandra: at least one host is required",
		)
	}

	consistency, err := gocql.ParseConsistencyWrapper(cfg.Consistency)
	if err != nil {
		return nil, apperr.Wrap(
			err,
			apperr.CodeInvalidInput,
			"cassandra: unknown consistency "+cfg.Consistency,
		)
	}

	cluster := gocql.NewCluster(cfg.Hosts...)

	applyTuning(cluster, cfg)

	cluster.Keyspace = cfg.Keyspace
	cluster.Consistency = consistency
	cluster.PageSize = cfg.PageSize

	if cfg.DisableHostDiscovery {
		err := pinContactPoint(cluster, cfg.Hosts)
		if err != nil {
			return nil, err
		}
	}

	cluster.PoolConfig.HostSelectionPolicy = hostPolicy(cfg)

	applySecurity(cluster, cfg)

	return cluster, nil
}

// applyTuning overrides the driver's defaults with each positive setting.
func applyTuning(cluster *gocql.ClusterConfig, cfg *Config) {
	if cfg.Port > 0 {
		cluster.Port = cfg.Port
	}

	if cfg.Timeout > 0 {
		cluster.Timeout = cfg.Timeout
	}

	if cfg.ConnectTimeout > 0 {
		cluster.ConnectTimeout = cfg.ConnectTimeout
	}

	if cfg.ReconnectInterval > 0 {
		cluster.ReconnectInterval = cfg.ReconnectInterval
	}

	if cfg.NumConns > 0 {
		cluster.NumConns = cfg.NumConns
	}
}

// applySecurity sets the password authenticator and TLS when configured.
func applySecurity(cluster *gocql.ClusterConfig, cfg *Config) {
	if cfg.Username != "" {
		cluster.Authenticator = gocql.PasswordAuthenticator{
			Username:              cfg.Username,
			Password:              cfg.Password,
			AllowedAuthenticators: nil,
		}
	}

	if cfg.TLS {
		var tlsConfig tls.Config

		tlsConfig.MinVersion = tls.VersionTLS12

		cluster.SslOpts = &gocql.SslOptions{
			Config:                 &tlsConfig,
			EnableHostVerification: true,
			CertPath:               "",
			KeyPath:                "",
			CaPath:                 "",
		}
	}
}

// hostPolicy picks the host-selection policy: token-aware over DC-aware round robin
// when the driver discovers the ring, plain DC-aware round robin when discovery is off.
// A pinned cluster has one endpoint, so token awareness routes nothing, and gocql
// v1.7.0's token-aware policy dereferences a nil host — crashing the process from a
// driver goroutine — once that endpoint drops out of its ring during an outage.
func hostPolicy(cfg *Config) gocql.HostSelectionPolicy {
	local := gocql.DCAwareRoundRobinPolicy(cfg.LocalDC)
	if cfg.DisableHostDiscovery {
		return local
	}

	return gocql.TokenAwareHostPolicy(local)
}

// pinContactPoint keeps cluster on its single IP-literal contact point: the initial
// peer lookup is skipped, and every address a ring refresh or topology event reports
// is translated back to the contact point, so a node advertising an address the
// client cannot route to stays reachable. Anything but one IP literal is
// CodeInvalidInput, since a translated address must be an IP.
func pinContactPoint(cluster *gocql.ClusterConfig, hosts []string) error {
	var value net.IP

	if len(hosts) == 1 {
		value = net.ParseIP(hosts[0])
	}

	if value == nil {
		return apperr.New(
			apperr.CodeInvalidInput,
			"cassandra: host discovery can be disabled only with one IP-literal host",
		)
	}

	port := cluster.Port

	cluster.DisableInitialHostLookup = true
	cluster.AddressTranslator = gocql.AddressTranslatorFunc(
		func(net.IP, int) (net.IP, int) { return value, port },
	)

	return nil
}
