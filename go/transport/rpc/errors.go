// Package rpc provides Connect RPC utilities for bidirectional mapping between
// domain AppErrors and Connect/gRPC status codes. An error about a request field
// (apperr.DetailField) also travels as a google.rpc.BadRequest field violation, and an
// error marked user-facing (apperr.DetailUserFacing) keeps its own message and travels
// with a google.rpc.LocalizedMessage; wire.FromError (FromRPCError) lifts either back, so
// a proxying service passes it on.
package rpc

import (
	"context"

	"connectrpc.com/connect/v2"
	"connectrpc.com/connect/v2/connectproto"
	"google.golang.org/genproto/googleapis/rpc/errdetails"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/rpc/wire"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

// Sanitize maps a domain AppError to a client-safe Connect code and a generic
// message, stripping any implementation detail (stack traces, SQL, upstream
// provider text) that must never reach an API consumer.
//
// It performs the mapping only — it does not touch the request context or build
// a connect.Error. ToConnectError uses it for the RPC's top-level error, while
// handlers that must embed a sanitized failure in a response body (e.g. the
// per-invite failures of a batch invite) call it directly and remain
// responsible for recording the real cause server-side.
func Sanitize(err error) (code connect.Code, message string) {
	c := apperr.Code(err)

	return wire.Code(c), wire.SafeMessage(c)
}

// ToConnectError maps a domain AppError to a Connect error code and returns a
// client-safe error.
//
// The real error is captured into the request's error sink (core/apperr.Capture) so the
// request-logging interceptor can record the true cause once, while the value
// returned to the client carries only a sanitized message. This prevents
// leaking stack traces, SQL errors, or other implementation details to API
// consumers.
//
// An error marked apperr.DetailUserFacing (apperr.UserFacing) was written for the
// caller, so it is sent with its own message instead, and with a
// google.rpc.LocalizedMessage detail (locale "en") carrying the same text, which
// wire.FromError lifts back so a proxying service re-sends it. Every other error keeps
// Sanitize's safe message.
//
// An error carrying apperr.DetailField also attaches a google.rpc.BadRequest field
// violation naming that field, so the caller learns which field was refused. Its
// description is the error's own message only when the error is marked
// apperr.DetailUserFacing (apperr.UserFacing); otherwise it is the code's fixed safe
// message, the same text the error itself is sent with.
func ToConnectError(ctx context.Context, err error) error {
	// Record the real error for the request logger before sanitizing it.
	apperr.Capture(ctx, err)

	code, msg := Sanitize(err)

	userMessage, userFacing := userFacingMessage(err)
	if userFacing {
		msg = userMessage
	}

	sent := connect.NewError(code, msg)

	if userFacing {
		if localized := localizedDetail(userMessage); localized != nil {
			sent = sent.WithDetail(localized)
		}
	}

	detail := violationDetail(err)
	if detail == nil {
		return sent
	}

	return sent.WithDetail(detail)
}

// userFacingMessage returns the message of the first AppError in err's chain when it is
// marked apperr.DetailUserFacing and its message is not empty; ok is false otherwise.
func userFacingMessage(err error) (message string, ok bool) {
	var appErr *apperr.AppError

	if !apperr.As(err, &appErr) || appErr.Details[apperr.DetailUserFacing] != "true" {
		return "", false
	}

	return appErr.Message, appErr.Message != ""
}

// localizedDetail builds the google.rpc.LocalizedMessage detail carrying a user-facing
// message, or nil when it cannot be encoded: the message itself is still sent.
func localizedDetail(message string) *connect.ErrorDetail {
	detail, encodeErr := connectproto.NewErrorDetail(&errdetails.LocalizedMessage{
		Locale:  wire.MessageLocale,
		Message: message,
	})
	if encodeErr != nil {
		return nil
	}

	return detail
}

// violationDetail builds the google.rpc.BadRequest detail for an error carrying
// apperr.DetailField, or nil when it carries none. A detail that cannot be encoded is
// left off: the sanitized error is still the answer.
func violationDetail(err error) *connect.ErrorDetail {
	var appErr *apperr.AppError

	if !apperr.As(err, &appErr) || appErr.Details[apperr.DetailField] == "" {
		return nil
	}

	description := wire.SafeMessage(appErr.Code)
	if appErr.Details[apperr.DetailUserFacing] == "true" {
		description = appErr.Message
	}

	detail, encodeErr := connectproto.NewErrorDetail(&errdetails.BadRequest{
		FieldViolations: []*errdetails.BadRequest_FieldViolation{{
			Field:            appErr.Details[apperr.DetailField],
			Description:      description,
			Reason:           "",
			LocalizedMessage: nil,
		}},
	})
	if encodeErr != nil {
		return nil
	}

	return detail
}

// FromRPCError maps a Connect or gRPC status error to a domain AppError, keeping the
// original in the chain (see wire.FromError, which owns the code table). Nil in returns
// nil; an error that already carries a code is returned unchanged; an unrecognized
// code or a plain error is CodeUnknown.
func FromRPCError(err error) error { return wire.FromError(err) }
