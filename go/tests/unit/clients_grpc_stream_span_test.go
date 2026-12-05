package unit_test

import (
	"context"
	"io"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/rpc/wire"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/decorate"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

// spanProbe observes the one client span a stream's operation opens.
type spanProbe struct {
	// ended is closed when the span ends.
	ended chan struct{}
	// recorded receives each error recorded on the span.
	recorded chan error
}

// isEnded reports whether the probed span has ended, waiting up to wait for it.
func (p *spanProbe) isEnded(wait time.Duration) bool {
	select {
	case <-p.ended:
		return true
	case <-time.After(wait):
		return false
	}
}

// probedDeps returns client-tier Deps whose tracer opens exactly one span, observed by
// the returned probe, plus timeout as the operation's deadline.
func probedDeps(t *testing.T, timeout time.Duration) (*decorate.Deps, *spanProbe) {
	t.Helper()

	ctrl := gomock.NewController(t)
	tracer := mocks.NewMockTracer(ctrl)
	span := mocks.NewMockSpan(ctrl)
	probe := &spanProbe{ended: make(chan struct{}), recorded: make(chan error, 1)}

	tracer.EXPECT().Start(gomock.Any(), gomock.Any(), gomock.Any()).Times(1).
		DoAndReturn(func(
			ctx context.Context, _ string, _ ...interfaces.SpanOption,
		) (context.Context, interfaces.Span) {
			return ctx, span
		})
	span.EXPECT().SetAttribute(gomock.Any(), gomock.Any()).AnyTimes()
	span.EXPECT().SetStatus(gomock.Any(), gomock.Any()).AnyTimes()
	span.EXPECT().RecordError(gomock.Any()).AnyTimes().
		Do(func(err error) { probe.recorded <- err })
	span.EXPECT().End().Times(1).Do(func() { close(probe.ended) })

	return fixtures.BuildRef(func(row *decorate.Deps) {
		row.Tracer = tracer
		row.Timeout = timeout
	}), probe
}

// openProbedStream opens a stream over a decorated conn whose wire returns stream (or
// openErr), with the tier's span observed by the returned probe.
func openProbedStream(
	ctx context.Context,
	t *testing.T,
	desc *grpc.StreamDesc,
	stream grpc.ClientStream,
) (grpc.ClientStream, *spanProbe) {
	t.Helper()

	deps, probe := probedDeps(t, time.Second)
	conn := dialDecorated(t, new(wireBase(textProbe, deps)), "",
		func(context.Context, string, any, any, *grpc.ClientConn,
			grpc.UnaryInvoker, ...grpc.CallOption,
		) error {
			return nil
		},
		func(context.Context, *grpc.StreamDesc, *grpc.ClientConn, string,
			grpc.Streamer, ...grpc.CallOption,
		) (grpc.ClientStream, error) {
			return stream, nil
		},
	)

	opened, err := conn.NewStream(ctx, desc, textStreamMethod)
	require.NoError(t, err)

	return opened, probe
}

// serverStreams is the descriptor of a server-streaming method.
func serverStreams() *grpc.StreamDesc {
	return &grpc.StreamDesc{
		StreamName: "", Handler: nil, ServerStreams: true, ClientStreams: false,
	}
}

// TestGRPCClientStream_SpanCoversTheWholeStream tests the client-tier span of a gRPC
// stream.
//
// Why this test is important:
//   - The server's span runs for the whole stream; a client span that ends when the
//     open returns (a fraction of a millisecond) hides where a streamed call's time
//     goes and drops the stream's failure from the client's trace and metrics.
//
// What it tests:
//   - The span is still open after the open and after a received message, and ends
//     once when RecvMsg returns io.EOF, with no error recorded.
//   - A receive that fails with a status ends the span with that failure recorded,
//     coded as the wire codes it, and the caller still gets the status unchanged.
//   - A stream abandoned by canceling its context ends the span.
//   - A client-streaming call's span ends when its one response arrives.
func TestGRPCClientStream_SpanCoversTheWholeStream(t *testing.T) {
	t.Parallel()

	t.Run("ends at io.EOF", func(t *testing.T) {
		t.Parallel()

		wired := mocks.NewMockClientStream(gomock.NewController(t))
		gomock.InOrder(
			wired.EXPECT().RecvMsg(gomock.Any()).Return(nil),
			wired.EXPECT().RecvMsg(gomock.Any()).Return(io.EOF),
		)

		stream, probe := openProbedStream(t.Context(), t, serverStreams(), wired)
		assert.False(t, probe.isEnded(streamSpanWait), "the span outlives the open")
		require.NoError(t, stream.RecvMsg(nil))
		assert.False(t, probe.isEnded(streamSpanWait), "the span outlives a message")
		require.ErrorIs(t, stream.RecvMsg(nil), io.EOF)
		assert.True(t, probe.isEnded(time.Second), "io.EOF ends the span")
		assert.Empty(t, probe.recorded)
	})

	t.Run("records a failing receive", func(t *testing.T) {
		t.Parallel()

		down := status.Error(codes.Unavailable, "gone")
		wired := mocks.NewMockClientStream(gomock.NewController(t))
		wired.EXPECT().RecvMsg(gomock.Any()).Return(down)

		stream, probe := openProbedStream(t.Context(), t, serverStreams(), wired)
		require.Equal(t, down, stream.RecvMsg(nil))
		require.True(t, probe.isEnded(time.Second))
		assert.Equal(
			t,
			apperr.Code(wire.FromError(down)),
			apperr.Code(recv(t, probe.recorded, textRecordedError)),
		)
	})

	testGRPCClientStreamSpanEndsWithoutEOF(t)
}

// testGRPCClientStreamSpanEndsWithoutEOF continues
// TestGRPCClientStream_SpanCoversTheWholeStream: the stream ends by its context or by
// a client-streaming call's response.
func testGRPCClientStreamSpanEndsWithoutEOF(t *testing.T) {
	t.Helper()

	t.Run("ends with the context", func(t *testing.T) {
		t.Parallel()

		ctx, cancel := context.WithCancel(t.Context())
		wired := mocks.NewMockClientStream(gomock.NewController(t))

		_, probe := openProbedStream(ctx, t, serverStreams(), wired)
		assert.False(t, probe.isEnded(streamSpanWait))
		cancel()
		assert.True(t, probe.isEnded(time.Second), "canceling the stream ends the span")
	})

	t.Run("client stream ends at its response", func(t *testing.T) {
		t.Parallel()

		wired := mocks.NewMockClientStream(gomock.NewController(t))
		wired.EXPECT().SendMsg(gomock.Any()).Return(nil)
		wired.EXPECT().CloseSend().Return(nil)
		wired.EXPECT().RecvMsg(gomock.Any()).Return(nil)

		stream, probe := openProbedStream(t.Context(), t, &grpc.StreamDesc{
			StreamName: "", Handler: nil, ServerStreams: false, ClientStreams: true,
		}, wired)
		require.NoError(t, stream.SendMsg(nil))
		require.NoError(t, stream.CloseSend())
		assert.False(t, probe.isEnded(streamSpanWait))
		require.NoError(t, stream.RecvMsg(nil))
		assert.True(t, probe.isEnded(time.Second), "the response ends the span")
	})
}

// TestClientBase_LifetimeBoundsOnlyTheOpen tests that a stream observed for its whole
// life keeps the open's timeout and no-retry semantics.
//
// Why this test is important:
//   - Moving the span to the stream's end must not move the client's deadline with it:
//     the timeout still bounds only the open, an overrun is torn down, and an open is
//     never retried.
//
// What it tests:
//   - An open that overruns the timeout is CodeTimeout, its context is canceled, it
//     runs once, and the span ends with the timeout recorded.
func TestClientBase_LifetimeBoundsOnlyTheOpen(t *testing.T) {
	t.Parallel()

	deps, probe := probedDeps(t, lifetimeOpenTimeout)
	base := wireBase(textProbe, deps)
	calls := 0
	canceled := make(chan struct{})

	_, _, err := base.Lifetime(t.Context(), textStreamOp,
		func(ctx context.Context) (struct{}, error) {
			calls++

			<-ctx.Done()
			close(canceled)

			return struct{}{}, ctx.Err()
		})
	assert.Equal(t, apperr.CodeTimeout, apperr.Code(err))
	assert.True(t, probe.isEnded(time.Second))
	assert.Equal(
		t,
		apperr.CodeTimeout,
		apperr.Code(recv(t, probe.recorded, textRecordedError)),
	)

	select {
	case <-canceled:
	case <-time.After(time.Second):
		t.Fatal("the abandoned open was not canceled")
	}

	assert.Equal(t, 1, calls, "an open is never retried")
}

const (
	// streamSpanWait is how long a test waits to see that a span has not ended.
	streamSpanWait = 20 * time.Millisecond

	// lifetimeOpenTimeout is the client timeout TestClientBase_LifetimeBoundsOnlyTheOpen
	// gives the open.
	lifetimeOpenTimeout = 20 * time.Millisecond
)

const (
	// textStreamMethod is the literal "/test.Service/Stream".
	textStreamMethod = "/test.Service/Stream"

	// textStreamOp is the literal "test.Service/Stream".
	textStreamOp = "test.Service/Stream"

	// textRecordedError is the literal "an error recorded on the span".
	textRecordedError = "an error recorded on the span"
)
