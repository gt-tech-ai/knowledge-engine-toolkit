// Package wire is the codec between RPC status codes (Connect and gRPC share one code
// space) and the domain's apperr codes. A decorated RPC client codes each framework
// error with FromError before its client tier sees it, so retry and the breaker classify
// an RPC failure by the same policy as every other client's, and turns the tier's result
// back into its framework's error with ToGRPC or ToConnect. transport/rpc maps the
// server side's errors through the same table.
package wire

import (
	"maps"

	"connectrpc.com/connect/v2"
	"connectrpc.com/connect/v2/connectproto"
	"google.golang.org/genproto/googleapis/rpc/errdetails"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
)

// mapping is the domain code and fixed message a wire status maps back to.
type mapping struct {
	// msg is the fixed, client-safe message attached to the wrapped error.
	msg string
	// code is the domain ErrorCode for the wire status.
	code apperr.ErrorCode
}

// fromWire maps each recognized wire status to its domain code — the inverse of Code.
// Unimplemented is the caller's error (a method the server lacks), so it is invalid
// input, never retried. Aborted is a concurrent modification (a compare-and-set the
// call lost), so it is CodeConflict: the caller re-reads and decides, and the transport
// never retries it or counts it against the peer's breaker. An unrecognized status
// maps to CodeUnknown.
func fromWire(c connect.Code) mapping {
	if m, ok := callerFault(c); ok {
		return m
	}

	switch c {
	case connect.CodeUnavailable:
		return mapping{code: apperr.CodeUpstream, msg: "upstream service unavailable"}
	case connect.CodeDeadlineExceeded:
		return mapping{code: apperr.CodeTimeout, msg: "deadline exceeded"}
	case connect.CodeCanceled:
		return mapping{code: apperr.CodeCanceled, msg: "request canceled"}
	case connect.CodeResourceExhausted:
		return mapping{code: apperr.CodeResourceExhausted, msg: "resource exhausted"}
	case connect.CodeInternal:
		return mapping{code: apperr.CodeInternal, msg: "internal server error"}
	default:
		return mapping{code: apperr.CodeUnknown, msg: "unknown error"}
	}
}

// callerFault maps the wire codes that blame the request: its content or its access
// (requestFault), or the state it met (stateFault).
func callerFault(c connect.Code) (mapping, bool) {
	if m, ok := requestFault(c); ok {
		return m, true
	}

	return stateFault(c)
}

// requestFault maps the wire codes that blame the request's content or its access.
func requestFault(c connect.Code) (mapping, bool) {
	switch c {
	case connect.CodeNotFound:
		return mapping{code: apperr.CodeNotFound, msg: "resource not found"}, true
	case connect.CodeInvalidArgument:
		return mapping{code: apperr.CodeInvalidInput, msg: "invalid input"}, true
	case connect.CodeUnimplemented:
		return mapping{code: apperr.CodeInvalidInput, msg: "unimplemented"}, true
	case connect.CodeOutOfRange:
		return mapping{code: apperr.CodeInvalidInput, msg: "out of range"}, true
	case connect.CodeUnauthenticated:
		return mapping{code: apperr.CodeUnauthorized, msg: "unauthenticated"}, true
	case connect.CodePermissionDenied:
		return mapping{code: apperr.CodeForbidden, msg: "permission denied"}, true
	default:
		return stdx.Zero[mapping](), false
	}
}

// stateFault maps the wire codes that blame the state the request met: a duplicate, a
// compare-and-set it lost, or a precondition the state must change to meet.
func stateFault(c connect.Code) (mapping, bool) {
	switch c {
	case connect.CodeAlreadyExists:
		return mapping{code: apperr.CodeConflict, msg: "resource already exists"}, true
	case connect.CodeAborted:
		return mapping{code: apperr.CodeConflict, msg: "concurrent modification"}, true
	case connect.CodeFailedPrecondition:
		return mapping{
			code: apperr.CodeFailedPrecondition,
			msg:  "failed precondition",
		}, true
	default:
		return stdx.Zero[mapping](), false
	}
}

// FromError codes a Connect or gRPC status error with its domain code, keeping the
// original in the chain (ToGRPC and ToConnect return it unchanged). Nil returns nil;
// an error that already carries a code is returned unchanged. Connect codes are
// preferred; otherwise a gRPC status is read (connect.CodeOf does not unwrap
// status.Error). An unrecognized code or a plain error is CodeUnknown.
//
// The first field violation of a downstream google.rpc.BadRequest is lifted into the
// error: its field becomes apperr.DetailField, apperr.DetailUserFacing is "true" and its
// description is the error's message (the downstream edge already applied the
// safe-message rule), so a service proxying the call re-attaches the violation.
//
// With no violation, a downstream google.rpc.LocalizedMessage is lifted the same way:
// its message becomes the error's message and apperr.DetailUserFacing is "true", since
// the downstream edge attaches one only to an error it sent with its own user-facing
// message.
func FromError(err error) error {
	if err == nil {
		return nil
	}

	if apperr.Code(err) != apperr.CodeUnknown {
		return err
	}

	errCode := connect.CodeOf(err)
	if errCode == connect.CodeUnknown {
		if st, ok := status.FromError(err); ok && st.Code() != codes.OK {
			errCode = connect.Code(st.Code())
		}
	}

	return liftDetails(err, fromWire(errCode))
}

// liftDetails wraps err with mapped's code: under the first BadRequest violation's
// description and field, else under the first LocalizedMessage's message (both marked
// user-facing), else under mapped's fixed message.
func liftDetails(err error, mapped mapping) error {
	if violation, lifted := firstViolation(err); lifted {
		return liftViolation(err, mapped.code, violation)
	}

	if message, localized := localizedMessage(err); localized {
		return markUserFacing(apperr.Wrap(err, mapped.code, message), nil)
	}

	return apperr.Wrap(err, mapped.code, mapped.msg)
}

// MessageLocale is the locale of the google.rpc.LocalizedMessage an edge attaches to an
// error sent with its own user-facing message.
const MessageLocale = "en"

// localizedMessage returns the message of the first google.rpc.LocalizedMessage detail
// err carries, a Connect error's or a gRPC status's; ok is false when it carries none or
// its message is empty.
func localizedMessage(err error) (message string, ok bool) {
	for _, detail := range downstreamDetails(err) {
		localized, isLocalized := detail.(*errdetails.LocalizedMessage)
		if isLocalized && localized.GetMessage() != "" {
			return localized.GetMessage(), true
		}
	}

	return "", false
}

// markUserFacing marks the AppError wrapped as user-facing (apperr.DetailUserFacing),
// adding extra to its details; an error that is not an AppError is returned unchanged.
func markUserFacing(wrapped error, extra map[string]string) error {
	var appErr *apperr.AppError

	if !apperr.As(wrapped, &appErr) {
		return wrapped
	}

	details := make(map[string]string, len(extra)+1)
	maps.Copy(details, extra)

	details[apperr.DetailUserFacing] = "true"

	return apperr.WithDetails(appErr, details)
}

// liftViolation wraps err with code and a violation's description as its message, and
// the violation's field as its details: the downstream edge already applied the
// safe-message rule to the description, so it is the message a proxying service
// re-attaches (apperr.DetailUserFacing).
func liftViolation(
	err error,
	code apperr.ErrorCode,
	violation *errdetails.BadRequest_FieldViolation,
) error {
	return markUserFacing(
		apperr.Wrap(err, code, violation.GetDescription()),
		map[string]string{apperr.DetailField: violation.GetField()},
	)
}

// firstViolation returns the first field violation of the first google.rpc.BadRequest
// detail err carries, a Connect error's or a gRPC status's; ok is false when it carries
// none.
func firstViolation(
	err error,
) (violation *errdetails.BadRequest_FieldViolation, ok bool) {
	for _, detail := range downstreamDetails(err) {
		request, isRequest := detail.(*errdetails.BadRequest)
		if isRequest && len(request.GetFieldViolations()) > 0 {
			return request.GetFieldViolations()[0], true
		}
	}

	return nil, false
}

// downstreamDetails returns the decoded error details of a Connect error or a gRPC
// status in err's chain; nothing when err is neither.
func downstreamDetails(err error) []any {
	var cerr *connect.Error

	if apperr.As(err, &cerr) {
		details := make([]any, 0, len(cerr.Details()))

		for _, detail := range cerr.Details() {
			decoded, decodeErr := connectproto.UnmarshalErrorDetail(detail)
			if decodeErr == nil {
				details = append(details, decoded)
			}
		}

		return details
	}

	st, isStatus := status.FromError(err)
	if !isStatus {
		return nil
	}

	return st.Details()
}

// Code maps a domain code to its wire status — the inverse of FromError's table.
func Code(code apperr.ErrorCode) connect.Code {
	return connect.Code(apperr.GRPCStatus(code))
}

// grpcStatus is a gRPC status error.
type grpcStatus interface {
	error

	// GRPCStatus returns the error's status.
	GRPCStatus() *status.Status
}

// ToGRPC returns err as a gRPC status error: the status the server sent when the chain
// carries one (so a caller sees the call's own failure verbatim), else a status of err's
// domain code (an open breaker, a full bulkhead, a client-tier timeout). Nil returns nil.
func ToGRPC(err error) error {
	if err == nil {
		return nil
	}

	var sent grpcStatus

	if apperr.As(err, &sent) {
		return sent
	}

	return status.Error(codes.Code(Code(apperr.Code(err))), err.Error())
}

// ToConnect returns err as a Connect error: the *connect.Error the server sent when the
// chain carries one, else one of err's domain code. Nil returns nil.
func ToConnect(err error) error {
	if err == nil {
		return nil
	}

	var cerr *connect.Error

	if apperr.As(err, &cerr) {
		return cerr
	}

	return connect.NewError(Code(apperr.Code(err)), err.Error()).WithCause(err)
}
