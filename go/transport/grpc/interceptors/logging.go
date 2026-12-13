package interceptors

import (
	"context"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/status"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/rpc/wire"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
)

// msgRequestFailed is the message of the access line of a failed RPC.
const msgRequestFailed = "gRPC request failed"

// LoggingServerInterceptor returns a server-side interceptor that logs the
// method, duration, and error (if any) for each RPC.
func LoggingServerInterceptor(logger interfaces.Logger) grpc.UnaryServerInterceptor {
	return unary(logging(logger))
}

// LoggingStreamServerInterceptor is LoggingServerInterceptor for streaming RPCs: one
// line when the stream ends.
func LoggingStreamServerInterceptor(
	logger interfaces.Logger,
) grpc.StreamServerInterceptor {
	return stream(logging(logger))
}

// logging writes one access line per RPC: info when it succeeds, and at the failure's
// own level when it fails (logFailure).
func logging(logger interfaces.Logger) around {
	return func(
		ctx context.Context, fullMethod string, next func(context.Context) error,
	) error {
		start := time.Now()
		err := next(ctx)
		duration := time.Since(start)

		if err != nil {
			logFailure(logger.WithContext(ctx), fullMethod, duration, err)

			return err
		}

		logger.WithContext(ctx).Info(
			"gRPC request completed",
			"method", fullMethod,
			"duration", duration,
			"code", "OK",
		)

		return nil
	}
}

// logFailure writes a failed RPC's access line at the level its domain code declares
// (apperr.LogLevel of the code the status maps to, clients/rpc/wire.FromError), the rule
// the Connect access log follows: an expected refusal (ResourceExhausted, NotFound,
// FailedPrecondition, …) at Info, an authentication or authorization refusal at Warn,
// and a fault at Error, so an error-log alert fires only on faults.
func logFailure(
	logger interfaces.Logger, fullMethod string, duration time.Duration, err error,
) {
	fields := []any{
		"method", fullMethod,
		"duration", duration,
		"code", status.Code(err).String(),
		"error", err.Error(),
	}

	level := apperr.LogLevel(apperr.Code(wire.FromError(err)))
	if level == apperr.SeverityInfo {
		logger.Info(msgRequestFailed, fields...)

		return
	}

	if level == apperr.SeverityWarn {
		logger.Warn(msgRequestFailed, fields...)

		return
	}

	logger.Error(msgRequestFailed, fields...)
}
