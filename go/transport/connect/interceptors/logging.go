package interceptors

import (
	"context"
	"net/http"
	"time"

	"connectrpc.com/connect/v2"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/rpc/wire"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
)

// msgRequestFailed is the message of the access line of a failed request.
const msgRequestFailed = "request failed"

// statusClientClosed is the non-standard status of a request the client abandoned.
const statusClientClosed = 499

// connectCodeToHTTPStatus maps a Connect error code to its HTTP status integer
// per the Connect protocol specification. Used to populate the numeric status log
// field, so a log-based alert can match on it (e.g. status >= 400).
func connectCodeToHTTPStatus(code connect.Code) int {
	if status, ok := clientFaultStatus(code); ok {
		return status
	}

	switch code {
	case connect.CodeUnimplemented:
		return http.StatusNotImplemented
	case connect.CodeUnavailable:
		return http.StatusServiceUnavailable
	case connect.CodeDeadlineExceeded:
		return http.StatusGatewayTimeout
	case connect.CodeCanceled:
		// 499 client-closed-request: the caller went away; not a server 5xx.
		return statusClientClosed
	default:
		return http.StatusInternalServerError
	}
}

// clientFaultStatus maps the codes that blame the request to their 4xx status.
func clientFaultStatus(code connect.Code) (int, bool) {
	switch code {
	case connect.CodeInvalidArgument,
		connect.CodeFailedPrecondition,
		connect.CodeOutOfRange:
		return http.StatusBadRequest, true
	case connect.CodeUnauthenticated:
		return http.StatusUnauthorized, true
	case connect.CodePermissionDenied:
		return http.StatusForbidden, true
	case connect.CodeNotFound:
		return http.StatusNotFound, true
	case connect.CodeAlreadyExists:
		return http.StatusConflict, true
	case connect.CodeResourceExhausted:
		return http.StatusTooManyRequests, true
	default:
		return 0, false
	}
}

// loggingInterceptor emits the single per-request access log for Connect RPCs of every
// shape. It is server-side: a client's calls are logged by the client tier
// (clients/rpc/connect/interceptors.ClientInterceptors).
type loggingInterceptor struct {
	// logger emits the per-request access log line.
	logger interfaces.Logger
}

// NewLoggingInterceptor returns the single per-request access log for Connect RPCs
// (unary and streaming). It installs a request error sink (core/apperr.WithSink) so the
// handler's error mapper can record the real domain error; on failure this interceptor
// logs exactly one line carrying that real error (not the sanitized client message) plus
// the procedure, duration, and HTTP status.
//
// A failure logs at the level its domain code declares (apperr.LogLevel): the code of the
// captured error, else the code the Connect status maps to (clients/rpc/wire.FromError).
// Expected client refusals log at Info, authentication and authorization refusals at
// Warn, and everything else at Error with the real error_cause, so a server-error alert
// fires only on genuine faults. Every failure line carries the numeric HTTP status
// field, so a status alert can still match it.
// Successful requests log once at Info. Health probes are not Connect RPCs, so
// they are not logged here.
func NewLoggingInterceptor(logger interfaces.Logger) connect.ServerInterceptor {
	access := loggingInterceptor{logger: logger}

	return func(next connect.ServerFunc) connect.ServerFunc {
		return func(
			ctx context.Context,
			spec connect.Spec,
			stream connect.ServerStream,
		) error {
			ctx = apperr.WithSink(ctx)

			start := time.Now()
			err := next(ctx, spec, stream)
			access.logAccess(ctx, spec.Procedure, time.Since(start), err)

			return err
		}
	}
}

// logAccess emits the one access line for a completed RPC (unary or stream); ctx must
// already carry the request error sink (core/apperr.WithSink).
func (i loggingInterceptor) logAccess(
	ctx context.Context, procedure string, duration time.Duration, err error,
) {
	currentLogger := i.logger.WithContext(ctx)
	if err == nil {
		currentLogger.Info(
			"request",
			"procedure",
			procedure,
			"duration",
			duration,
			"status",
			http.StatusOK,
		)

		return
	}

	// Prefer the real domain error captured by the error mapper over the sanitized client
	// error, so the log records the true cause (expanded to error_code / error_cause by
	// the structured logger).
	logErr := err
	coded := wire.FromError(err)

	realErr := apperr.Captured(ctx)
	if realErr != nil {
		logErr = realErr
		coded = realErr
	}

	var connectErr *connect.Error

	status := http.StatusInternalServerError
	if apperr.As(err, &connectErr) {
		status = connectCodeToHTTPStatus(connectErr.Code())
	}

	fields := []any{
		"procedure", procedure,
		"duration", duration,
		"status", status,
		"error", logErr,
	}

	level := apperr.LogLevel(apperr.Code(coded))
	if level == apperr.SeverityInfo {
		currentLogger.Info(msgRequestFailed, fields...)

		return
	}

	if level == apperr.SeverityWarn {
		currentLogger.Warn(msgRequestFailed, fields...)

		return
	}

	currentLogger.Error(msgRequestFailed, fields...)
}
