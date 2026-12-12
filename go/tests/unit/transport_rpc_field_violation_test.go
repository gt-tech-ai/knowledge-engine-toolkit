package unit_test

import (
	"context"
	stderrors "errors"
	"testing"

	"connectrpc.com/connect/v2"
	"connectrpc.com/connect/v2/connectproto"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/genproto/googleapis/rpc/errdetails"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/rpc/wire"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/transport/rpc"
)

const (
	// violationField is the field the tests' violations name.
	violationField = "policy.name"

	// violationText is the user-facing description the tests' violations carry.
	violationText = "name is too long"
)

// violation builds one google.rpc.BadRequest field violation.
func violation(field, description string) *errdetails.BadRequest_FieldViolation {
	return &errdetails.BadRequest_FieldViolation{
		Field:            field,
		Description:      description,
		Reason:           "",
		LocalizedMessage: nil,
	}
}

// fieldError is an INVALID_INPUT error about one request field.
func fieldError(message, field string) *apperr.AppError {
	return apperr.WithDetails(
		apperr.InvalidInput(message),
		map[string]string{apperr.DetailField: field},
	)
}

// violationsOf decodes the google.rpc.BadRequest violations a Connect error carries.
func violationsOf(t *testing.T, err error) []*errdetails.BadRequest_FieldViolation {
	t.Helper()

	cerr, isConnect := stderrors.AsType[*connect.Error](err)
	require.True(t, isConnect, "expected a *connect.Error")

	var out []*errdetails.BadRequest_FieldViolation

	for _, detail := range cerr.Details() {
		msg, decodeErr := connectproto.UnmarshalErrorDetail(detail)
		require.NoError(t, decodeErr)

		if request, isRequest := msg.(*errdetails.BadRequest); isRequest {
			out = append(out, request.GetFieldViolations()...)
		}
	}

	return out
}

// TestToConnectError_AttachesFieldViolation tests that an error about a request field
// reaches the caller as a google.rpc.BadRequest violation, and that the violation's
// description is safe to send.
//
// Why this test is important:
//   - A caller can fix a refused request only if it learns which field was refused; but
//     an error's own message is written for operators, so the description is the
//     message only when the error says it was written for the caller.
//
// What it tests:
//   - a field error marked UserFacing carries one violation with the field and the
//     error's own message;
//   - an unmarked INVALID_INPUT field error's violation says "invalid input", not its own
//     message;
//   - an error with no field detail carries no BadRequest.
func TestToConnectError_AttachesFieldViolation(t *testing.T) {
	t.Parallel()

	ctx := apperr.WithSink(context.Background())

	marked := violationsOf(t, rpc.ToConnectError(ctx,
		apperr.UserFacing(fieldError(violationText, violationField))))
	require.Len(t, marked, 1)
	assert.Equal(t, violationField, marked[0].GetField())
	assert.Equal(t, violationText, marked[0].GetDescription())

	unmarked := violationsOf(t, rpc.ToConnectError(ctx,
		fieldError("name matches /etc/passwd", violationField)))
	require.Len(t, unmarked, 1)
	assert.Equal(t, "invalid input", unmarked[0].GetDescription())

	assert.Empty(t, violationsOf(t, rpc.ToConnectError(ctx, apperr.InvalidInput("bad"))))
}

// TestWire_FromErrorLiftsFieldViolation tests that a downstream BadRequest violation is
// lifted back into the error's details, so a service proxying the call can send it on.
//
// Why this test is important:
//   - Without the lift, a field violation from a downstream service is lost at the first
//     proxy and the caller gets only "invalid input".
//
// What it tests:
//   - a Connect error carrying a BadRequest with a violation becomes an AppError whose
//     DetailField is the first violation's field, marked user-facing, whose message is
//     the violation's description and whose chain still holds the original error;
//   - re-attaching it through ToConnectError reproduces the violation;
//   - a Connect error with no BadRequest lifts no field.
func TestWire_FromErrorLiftsFieldViolation(t *testing.T) {
	t.Parallel()

	request := &errdetails.BadRequest{
		FieldViolations: []*errdetails.BadRequest_FieldViolation{
			violation(violationField, violationText),
			violation("policy.other", "ignored"),
		},
	}
	detail, err := connectproto.NewErrorDetail(request)
	require.NoError(t, err)

	downstream := connect.NewError(connect.CodeInvalidArgument, "invalid input").
		WithDetail(detail)

	lifted, isApp := stderrors.AsType[*apperr.AppError](wire.FromError(downstream))
	require.True(t, isApp)
	assert.Equal(t, apperr.CodeInvalidInput, lifted.Code)
	assert.Equal(t, violationField, lifted.Details[apperr.DetailField])
	assert.Equal(t, "true", lifted.Details[apperr.DetailUserFacing])
	assert.Equal(t, violationText, lifted.Message)
	require.ErrorIs(t, lifted, downstream)

	again := violationsOf(
		t,
		rpc.ToConnectError(apperr.WithSink(context.Background()), lifted),
	)
	require.Len(t, again, 1)
	assert.Equal(t, violationText, again[0].GetDescription())

	plain, plainApp := stderrors.AsType[*apperr.AppError](
		wire.FromError(connect.NewError(connect.CodeInvalidArgument, "bad")),
	)
	require.True(t, plainApp)
	assert.NotContains(t, plain.Details, apperr.DetailField)
}
