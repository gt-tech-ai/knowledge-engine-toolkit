package decorate

import (
	"context"
	"slices"
	"time"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
)

// Layer names one decoration layer of a tier.
type Layer int

const (
	// LayerRecovery turns a panic into an INTERNAL error; it needs no collaborator.
	LayerRecovery Layer = iota + 1

	// LayerTracing opens a span per operation (Deps.Tracer).
	LayerTracing

	// LayerMetrics records the tier's RED series (Deps.Metrics).
	LayerMetrics

	// LayerLogging logs each operation (Deps.Logger).
	LayerLogging

	// LayerAuth authorizes "<name>.<op>" (Deps.Auth).
	LayerAuth

	// LayerTimeout bounds each operation (Deps.Timeout).
	LayerTimeout

	// LayerCircuitBreaker sheds calls while the breaker is open (Deps.Breaker).
	LayerCircuitBreaker

	// LayerRetry retries transient failures outside a transaction (Deps.Retrier).
	LayerRetry

	// LayerBulkhead bounds the operations in flight (Deps.Bulkhead): it waits for a slot,
	// or, with Deps.ShedLoad, rejects at once when full.
	LayerBulkhead

	// LayerRateLimit rejects operations over the limiter's rate (Deps.RateLimiter).
	LayerRateLimit
)

// Tier is one request tier's decoration: its name (the metric, log and span-attribute
// prefix) and its layers, outermost first. Each tier package declares its Tier as data.
type Tier struct {
	// Name is the tier label ("pipeline", "workflow", "service", "repository", "job",
	// "client").
	Name string

	// Order lists the tier's layers, outermost first.
	Order []Layer

	// SpanKind is the kind of the tracing layer's spans; the zero value is internal,
	// and the clients tier's is client (an outbound call).
	SpanKind interfaces.SpanKind

	// Edge marks the outermost seam of a request (the controllers tier): its logging
	// layer logs a failure once, at Warn for a client fault and at Error otherwise,
	// where an inner tier logs it at Debug.
	Edge bool
}

// Deps carries the collaborators a tier's layers use. A nil collaborator, or a zero
// Timeout, leaves its layer out; recovery needs none and is applied wherever the tier
// orders it unless SkipRecovery is set. Decorations.Deps builds a Deps from config.
type Deps struct {
	// Observability backs the logging, metrics and tracing layers.
	Observability

	// Auth authorizes an operation by its "<name>.<op>" action.
	Auth func(ctx context.Context, action string) error

	// Retrier backs the retry layer.
	Retrier interfaces.Retrier

	// Breaker backs the circuit-breaker layer.
	Breaker interfaces.CircuitBreaker

	// Bulkhead backs the bulkhead layer.
	Bulkhead interfaces.Bulkhead

	// RateLimiter backs the rate-limit layer.
	RateLimiter interfaces.RateLimiter

	// PanicLogger logs a recovered panic (its value and stack); nil falls back to
	// Logger. Build sets it whenever recovery is on, so a panic is logged even in a
	// tier whose logging layer is off.
	PanicLogger interfaces.Logger

	// Timeout bounds each operation.
	Timeout time.Duration

	// SkipRecovery leaves the recovery layer out (the config turned it off).
	SkipRecovery bool

	// ShedLoad makes the bulkhead reject an operation when it is full instead of
	// waiting for a slot (a server sheds; a client queues).
	ShedLoad bool
}

// WithoutRetry returns d with no retrier, for an operation that is not idempotent (a
// create whose commit may have landed).
func (d *Deps) WithoutRetry() Deps {
	out := *d

	out.Retrier = nil

	return out
}

// panicLogger is the logger a recovered panic is logged to: PanicLogger, else Logger.
func (d *Deps) panicLogger() interfaces.Logger {
	if d.PanicLogger != nil {
		return d.PanicLogger
	}

	return d.Logger
}

// Chain builds the tier's middleware chain for the subject named name from d.
// d must not be nil.
func (t Tier) Chain(name string, d *Deps) OpMiddleware {
	mws := make([]OpMiddleware, 0, len(t.Order))
	for _, layer := range t.Order {
		if mw := t.Middleware(layer, name, d); mw != nil {
			mws = append(mws, mw)
		}
	}

	return Chain(mws...)
}

// Middleware returns the middleware for one of the tier's layers over the subject named
// name, or nil when d lacks its collaborator. A protocol adapter (a server's
// interceptors) walks Order with it, standing in its own interceptor for a layer it
// implements natively. The resilience layers (timeout, circuit breaker, retry, bulkhead,
// rate limit) report through an Observer bound to the tier and name, built only once the
// layer's collaborator is known to be set, so an absent layer registers no series.
// d must not be nil.
func (t Tier) Middleware(layer Layer, name string, deps *Deps) OpMiddleware {
	observe := func() Observer { return newObserver(t.Name, name, deps) }

	switch layer {
	case LayerRecovery, LayerTracing, LayerMetrics, LayerLogging:
		return t.observabilityMiddleware(layer, name, deps)
	case LayerAuth, LayerTimeout, LayerCircuitBreaker:
		return callMiddleware(layer, name, deps, observe)
	case LayerRetry, LayerBulkhead, LayerRateLimit:
		return loadMiddleware(layer, deps, observe)
	default:
		return nil
	}
}

// callMiddleware builds the auth, timeout or circuit breaker layer; the timeout and
// breaker layers report through the Observer observe builds.
func callMiddleware(
	layer Layer,
	name string,
	dRef *Deps,
	observe func() Observer,
) OpMiddleware {
	deps := *dRef

	if layer == LayerAuth {
		if deps.Auth == nil {
			return nil
		}

		return NewAuth(name, deps.Auth)
	}

	if layer == LayerTimeout {
		if deps.Timeout <= 0 {
			return nil
		}

		return NewTimeout(deps.Timeout, observe())
	}

	return when(
		deps.Breaker,
		func() OpMiddleware { return NewCircuitBreaker(deps.Breaker, observe()) },
	)
}

// loadMiddleware builds the retry, bulkhead or rate limit layer, each reporting through
// the Observer observe builds.
func loadMiddleware(layer Layer, dRef *Deps, observe func() Observer) OpMiddleware {
	deps := *dRef

	if layer == LayerRetry {
		return when(
			deps.Retrier,
			func() OpMiddleware { return NewRetry(deps.Retrier, observe()) },
		)
	}

	if layer == LayerBulkhead {
		return when(
			deps.Bulkhead,
			func() OpMiddleware { return bulkheadLayer(&deps, observe()) },
		)
	}

	return when(
		deps.RateLimiter,
		func() OpMiddleware { return NewRateLimit(deps.RateLimiter, observe()) },
	)
}

// bulkheadLayer builds the bulkhead layer, shedding load when the config asks for it.
func bulkheadLayer(deps *Deps, obs Observer) OpMiddleware {
	if deps.ShedLoad {
		return NewSheddingBulkhead(deps.Bulkhead, obs)
	}

	return NewBulkhead(deps.Bulkhead, obs)
}

// when builds the middleware only when its collaborator is set.
func when[C comparable](collaborator C, build func() OpMiddleware) OpMiddleware {
	var unset C

	if collaborator == unset {
		return nil
	}

	return build()
}

// Subject builds the Subject that runs every operation of the subject named name through
// the tier's chain over d: a pipeline stage, a job or a gate, whose one operation is
// named where it is built.
// d must not be nil.
func (t Tier) Subject(name string, d *Deps) Subject {
	return Subject{all: t.chains(name, d), name: name, ops: nil, view: 0}
}

// observabilityMiddleware builds the recovery, tracing, metrics or logging layer.
func (t Tier) observabilityMiddleware(layer Layer, name string, dRef *Deps) OpMiddleware {
	deps := *dRef

	if layer == LayerTracing {
		return when(
			deps.Tracer,
			func() OpMiddleware { return NewTracing(deps.Tracer, t.Name, name, t.SpanKind) },
		)
	}

	if layer == LayerMetrics {
		return when(
			deps.Metrics,
			func() OpMiddleware { return NewMetrics(deps.Metrics, t.Name, name) },
		)
	}

	if layer == LayerLogging {
		return when(
			deps.Logger,
			func() OpMiddleware {
				return loggingMW{
					logger: deps.Logger,
					tier:   t.Name,
					name:   name,
					edge:   t.Edge,
				}
			},
		)
	}

	if deps.SkipRecovery {
		return nil
	}

	return NewRecovery(deps.panicLogger(), t.Name, name)
}

// chains builds the chains one operation can run on from d.
func (t Tier) chains(name string, deps *Deps) chains {
	streaming := deps.WithoutRetry()

	streaming.Timeout = 0

	return chains{
		full: t.Chain(name, deps),
		once: t.Chain(name, new(deps.WithoutRetry())),
		observed: t.Chain(
			name,
			&Deps{
				Observability: deps.Observability,
				Auth:          nil,
				Retrier:       nil,
				Breaker:       nil,
				Bulkhead:      nil,
				RateLimiter:   nil,
				PanicLogger:   nil,
				Timeout:       0,
				SkipRecovery:  false,
				ShedLoad:      false,
			},
		),
		streaming: t.Chain(name, &streaming),
		gated:     t.unobserved().Chain(name, &streaming),
		timeout:   deps.Timeout,
	}
}

// unobserved returns t without its tracing, metrics and logging layers: the gates
// (bulkhead, breaker, rate limit, auth, recovery) that run inside an operation another
// chain observes.
func (t Tier) unobserved() Tier {
	out := t

	out.Order = slices.DeleteFunc(slices.Clone(t.Order), func(layer Layer) bool {
		return layer == LayerTracing || layer == LayerMetrics || layer == LayerLogging
	})

	return out
}

// chains are one operation's middleware chains: as configured, with the retry layer off
// (a write that must not replay), with the observability layers only (a statement
// inside a caller's transaction, which must not time out, break or retry on its own),
// and without retry and timeout (a stream's open), with or without observability.
type chains struct {
	// full is the chain as configured.
	full OpMiddleware

	// once is full without the retry layer.
	once OpMiddleware

	// observed is the tracing, metrics and logging layers only.
	observed OpMiddleware

	// streaming is full without the retry and timeout layers, for opening a stream whose
	// deadline the caller owns.
	streaming OpMiddleware

	// gated is streaming without the observability layers, for opening a stream whose
	// whole life the observed chain covers (client.Base.Lifetime).
	gated OpMiddleware

	// timeout is the operation's configured deadline (zero: none).
	timeout time.Duration
}

// pick returns the chain v selects.
func (c *chains) pick(v view) OpMiddleware {
	switch v {
	case viewOnce:
		return c.once
	case viewObserved:
		return c.observed
	case viewStreaming:
		return c.streaming
	case viewGated:
		return c.gated
	case viewFull:
		return c.full
	}

	return c.full
}

// view selects which of an operation's chains a Subject runs it on.
type view int

const (
	// viewFull runs an operation on its chain as configured.
	viewFull view = iota

	// viewOnce runs an operation without the retry layer.
	viewOnce

	// viewObserved runs an operation with the observability layers only.
	viewObserved

	// viewStreaming runs an operation without the retry and timeout layers.
	viewStreaming

	// viewGated runs an operation without the retry, timeout and observability layers.
	viewGated
)

// Subject runs one component's operations through its tier's chains. Built by
// Decorations.NewSubject from the component's contract, it holds one set of chains per
// operation, each resolved from that operation's own config key ("<name>.<op>"), and an
// operation the contract does not have fails. Built by Tier.Subject (a pipeline stage, a
// job, a gate), one set of chains serves every operation. It is embeddable: a type that
// embeds it gets Name, Exec and ExecOnce. The zero Subject runs operations undecorated.
type Subject struct {
	// ops maps each declared operation to its chains; nil runs every operation on all.
	ops map[string]chains

	// all are the component's chains, for a Subject with no declared operations.
	all chains

	// name is the component's dotted name, the label of every chain.
	name string

	// view selects the chain each operation runs on.
	view view
}

// Name returns the component's name.
func (s *Subject) Name() string { return s.name }

// Once returns s running every operation without its retry layer, for a write whose
// commit may have landed (a create, a claim).
func (s *Subject) Once() Subject {
	out := *s

	out.view = viewOnce

	return out
}

// Observed returns s running every operation with its observability layers only, for a
// statement that runs inside a caller's transaction.
func (s *Subject) Observed() Subject {
	out := *s

	out.view = viewObserved

	return out
}

// Component returns s running any operation on the component's own chains, labeled by
// its name: for an operation named outside the contract (a background loop's pass, named
// by its loop), which the config tunes with the component.
func (s *Subject) Component() Subject {
	out := *s

	out.ops = nil

	return out
}

// Streaming returns s running every operation without its retry and timeout layers, for
// opening a stream whose deadline the caller sets from Timeout.
func (s *Subject) Streaming() Subject {
	out := *s

	out.view = viewStreaming

	return out
}

// Gated returns s running every operation without its retry, timeout and
// observability layers: only its gates (bulkhead, breaker, rate limit, auth, recovery),
// for opening a stream inside an operation that Observed runs for the stream's whole
// life, so the stream is gated once at its open yet traced, measured and logged until
// it ends.
func (s *Subject) Gated() Subject {
	out := *s

	out.view = viewGated

	return out
}

// Timeout returns the deadline configured for the operation op (zero when none, or when
// s does not declare op).
func (s *Subject) Timeout(op string) time.Duration {
	if s.ops == nil {
		return s.all.timeout
	}

	return s.ops[op].timeout
}

// Exec runs fn as the operation op through its chain and returns its result unmodified.
// On a Subject built from a contract, an op the contract does not have is CodeInternal
// and fn does not run.
func (s *Subject) Exec[R any](
	ctx context.Context,
	operation string,
	callback func(context.Context) (R, error),
) (R, error) {
	secondChains := s.all
	if s.ops != nil {
		var ok bool

		if secondChains, ok = s.ops[operation]; !ok {
			var zero R

			return zero, apperr.New(
				apperr.CodeInternal,
				"decorate: "+s.name+" has no operation "+operation,
			)
		}
	}

	mw := secondChains.pick(s.view)
	if mw == nil {
		return callback(ctx)
	}

	return Exec(ctx, mw, operation, callback)
}

// ExecOnce runs fn as the operation op without its retry layer.
func (s *Subject) ExecOnce[R any](
	ctx context.Context,
	op string,
	fn func(context.Context) (R, error),
) (R, error) {
	return new(s.Once()).Exec(ctx, op, fn)
}
