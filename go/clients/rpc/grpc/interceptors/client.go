// Package interceptors runs a gRPC client connection's calls through the client tier
// (client.Tier): ClientOptions installs it as dial options, carrying the trace context
// and the service token on every call.
package interceptors

import (
	"context"
	"io"
	"strings"

	"google.golang.org/grpc"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/client"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/rpc/wire"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

// ClientOptions returns the dial options that run every call on a connection through
// base, the client tier, so an RPC client is decorated like every other client — its
// layers switched and tuned by the clients tier of the decoration config:
//
//   - A unary call runs as the operation named by its method ("pkg.Service/Method"),
//     retried when the tier retries; each attempt gets the tier's deadline, span,
//     metrics and log line.
//   - A stream runs through base.Lifetime: its span, metrics and log line cover the
//     whole stream, ending with its final status, while the open alone is gated (never
//     retried, the tier's timeout bounding only the open), so a long-lived stream
//     outlives any call budget and holds no bulkhead slot.
//
// Inside each attempt the active trace context is injected into the outgoing metadata
// (so the server continues this trace) and, when serviceToken is set, the
// service-to-service bearer token. The status error a server returns is coded for the
// tier (wire.FromError) and handed back to the caller unchanged; a failure the tier
// produced itself (an open breaker, a full bulkhead, a timeout) becomes the status of
// its code.
// base must not be nil.
func ClientOptions(base *client.Base, serviceToken string) []grpc.DialOption {
	return []grpc.DialOption{
		grpc.WithChainUnaryInterceptor(unaryClient(base, serviceToken)),
		grpc.WithChainStreamInterceptor(streamClient(base, serviceToken)),
	}
}

// unaryClient runs each unary call through base.
func unaryClient(baseRef *client.Base, token string) grpc.UnaryClientInterceptor {
	base := *baseRef

	return func(
		ctx context.Context,
		method string,
		req, reply any,
		clientConn *grpc.ClientConn,
		invoker grpc.UnaryInvoker,
		opts ...grpc.CallOption,
	) error {
		return wire.ToGRPC(
			base.Do(ctx, operation(method), func(ctx context.Context) error {
				return wire.FromError(
					invoker(
						outgoing(ctx, token),
						method,
						req,
						reply,
						clientConn,
						opts...),
				)
			}),
		)
	}
}

// streamClient opens each stream through base.Lifetime, so the stream's client span,
// metrics and log line cover the stream until it ends (see observedStream), while the
// open alone is gated, never retried and bounded by the client's timeout.
func streamClient(baseRef *client.Base, token string) grpc.StreamClientInterceptor {
	base := *baseRef

	return func(
		ctx context.Context,
		desc *grpc.StreamDesc,
		clientConn *grpc.ClientConn,
		method string,
		streamer grpc.Streamer,
		opts ...grpc.CallOption,
	) (grpc.ClientStream, error) {
		stream, end, err := base.Lifetime(ctx, operation(method), func(
			ctx context.Context,
		) (grpc.ClientStream, error) {
			s, err := streamer(outgoing(ctx, token), desc, clientConn, method, opts...)

			return s, wire.FromError(err)
		})
		if err != nil {
			return nil, wire.ToGRPC(err)
		}

		return &observedStream{
			ClientStream:  stream,
			end:           end,
			serverStreams: desc.ServerStreams,
		}, nil
	}
}

// observedStream is a client stream that ends its operation (client.Base.Lifetime)
// when the stream ends: RecvMsg returning io.EOF (a clean end) or an error, or a
// non-server-streaming call's one response arriving. A failed SendMsg needs no hook:
// gRPC reports the stream's status through the RecvMsg that follows it, and the
// stream's context ending ends the operation too, inside Lifetime. Every call's result
// reaches the caller unchanged.
type observedStream struct {
	grpc.ClientStream

	// end ends the stream's operation with its final error (nil for a clean end).
	end func(error)

	// serverStreams is set for a server or bidirectional stream, whose end is io.EOF;
	// otherwise the stream ends with its one response.
	serverStreams bool
}

// RecvMsg receives the next message, ending the operation when the stream is done.
func (s *observedStream) RecvMsg(m any) error {
	err := s.ClientStream.RecvMsg(m)

	switch {
	case apperr.StdIs(err, io.EOF):
		s.end(nil)
	case err != nil:
		s.end(wire.FromError(err))
	case !s.serverStreams:
		s.end(nil)
	default:
	}

	return err
}

// outgoing returns ctx carrying the active trace context and the service token in its
// outgoing metadata.
func outgoing(ctx context.Context, token string) context.Context {
	return withServiceToken(injectTraceContext(ctx), token)
}

// operation names a call's operation by its method without the leading slash.
func operation(method string) string { return strings.TrimPrefix(method, "/") }
