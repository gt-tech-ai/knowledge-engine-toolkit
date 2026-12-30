package unit_test

import (
	"context"
	stderrors "errors"
	"net/http"
	"testing"

	"connectrpc.com/connect/v2"
	"connectrpc.com/connect/v2/connectproto"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/genproto/googleapis/rpc/errdetails"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/encoding/protojson"
	"google.golang.org/protobuf/types/known/anypb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/rpc/wire"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	codec "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/jsonapi"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/transport/rpc"
)

const (
	// refusalText is the user-facing message the tests' refusals carry.
	refusalText = "the budget for this workspace is spent until the first of the month"

	// safePrecondition is FAILED_PRECONDITION's fixed client-safe message.
	safePrecondition = "failed precondition"
)

// userFacingRefusal is a FAILED_PRECONDITION refusal marked user-facing.
func userFacingRefusal() *apperr.AppError {
	return apperr.UserFacing(apperr.New(apperr.CodeFailedPrecondition, refusalText))
}

// connectErrorOf asserts err is a *connect.Error and returns it.
func connectErrorOf(t *testing.T, err error) *connect.Error {
	t.Helper()

	cerr, isConnect := stderrors.AsType[*connect.Error](err)
	require.True(t, isConnect, "expected a *connect.Error")

	return cerr
}

// localizedMessagesOf decodes the google.rpc.LocalizedMessage details a Connect error
// carries.
func localizedMessagesOf(
	t *testing.T,
	cerr *connect.Error,
) []*errdetails.LocalizedMessage {
	t.Helper()

	var out []*errdetails.LocalizedMessage

	for _, detail := range cerr.Details() {
		msg, decodeErr := connectproto.UnmarshalErrorDetail(detail)
		require.NoError(t, decodeErr)

		if localized, isLocalized := msg.(*errdetails.LocalizedMessage); isLocalized {
			out = append(out, localized)
		}
	}

	return out
}

// TestToConnectError_SendsUserFacingMessage tests that an error marked user-facing
// reaches the caller with its own message and a LocalizedMessage detail.
//
// Why this test is important:
//   - A refusal written for the caller (a spent budget, a closed resource) is useless as
//     the code's fixed text ("failed precondition"); the caller must see why it was
//     refused, and a proxying service needs a structured detail to pass it on.
//
// What it tests:
//   - a user-facing FAILED_PRECONDITION is sent as CodeFailedPrecondition with its own
//     message;
//   - it carries exactly one LocalizedMessage, locale "en", with the same message.
func TestToConnectError_SendsUserFacingMessage(t *testing.T) {
	t.Parallel()

	cerr := connectErrorOf(t,
		rpc.ToConnectError(apperr.WithSink(context.Background()), userFacingRefusal()))

	assert.Equal(t, connect.CodeFailedPrecondition, cerr.Code())
	assert.Equal(t, refusalText, cerr.Message())

	localized := localizedMessagesOf(t, cerr)
	require.Len(t, localized, 1)
	assert.Equal(t, wire.MessageLocale, localized[0].GetLocale())
	assert.Equal(t, refusalText, localized[0].GetMessage())
}

// TestToConnectError_KeepsSafeMessageWhenNotUserFacing tests that an error not marked
// user-facing still gets only its code's safe message and no LocalizedMessage.
//
// Why this test is important:
//   - An unmarked message is written for operators and may hold SQL, paths or provider
//     text; sending it would leak implementation detail to every API consumer.
//
// What it tests:
//   - an unmarked FAILED_PRECONDITION is sent with "failed precondition", not its own
//     message, and carries no LocalizedMessage;
//   - a user-facing error with an empty message falls back to the safe message.
func TestToConnectError_KeepsSafeMessageWhenNotUserFacing(t *testing.T) {
	t.Parallel()

	ctx := apperr.WithSink(context.Background())
	internalText := "row lock held by pid 4242 on table budgets"

	cerr := connectErrorOf(t,
		rpc.ToConnectError(ctx, apperr.New(apperr.CodeFailedPrecondition, internalText)))
	assert.Equal(t, safePrecondition, cerr.Message())
	assert.NotContains(t, cerr.Error(), internalText)
	assert.Empty(t, localizedMessagesOf(t, cerr))

	empty := connectErrorOf(t, rpc.ToConnectError(ctx,
		apperr.UserFacing(apperr.New(apperr.CodeFailedPrecondition, ""))))
	assert.Equal(t, safePrecondition, empty.Message())
	assert.Empty(t, localizedMessagesOf(t, empty))
}

// TestWire_FromErrorLiftsLocalizedMessage tests that a user-facing message survives a
// hop: ToConnectError at one edge, FromError at the proxy, ToConnectError again.
//
// Why this test is important:
//   - A service that proxies a call codes the downstream error and re-sends it through
//     its own edge; without the lift the proxy's edge would replace the downstream
//     message with the code's fixed text.
//
// What it tests:
//   - FromError of the sent error is a FAILED_PRECONDITION AppError, marked user-facing,
//     whose message is the original one and whose chain holds the downstream error;
//   - the proxy's ToConnectError sends the same message again;
//   - the same lift works from a gRPC status carrying the detail;
//   - a Connect error with no LocalizedMessage keeps the code's fixed message, unmarked.
func TestWire_FromErrorLiftsLocalizedMessage(t *testing.T) {
	t.Parallel()

	ctx := apperr.WithSink(context.Background())
	sent := rpc.ToConnectError(ctx, userFacingRefusal())

	lifted, isApp := stderrors.AsType[*apperr.AppError](wire.FromError(sent))
	require.True(t, isApp)
	assert.Equal(t, apperr.CodeFailedPrecondition, lifted.Code)
	assert.Equal(t, refusalText, lifted.Message)
	assert.Equal(t, "true", lifted.Details[apperr.DetailUserFacing])
	require.ErrorIs(t, lifted, sent)

	again := connectErrorOf(t, rpc.ToConnectError(ctx, lifted))
	assert.Equal(t, refusalText, again.Message())

	st, err := status.New(codes.FailedPrecondition, refusalText).WithDetails(
		&errdetails.LocalizedMessage{Locale: wire.MessageLocale, Message: refusalText})
	require.NoError(t, err)

	fromGRPC, grpcApp := stderrors.AsType[*apperr.AppError](wire.FromError(st.Err()))
	require.True(t, grpcApp)
	assert.Equal(t, refusalText, fromGRPC.Message)
	assert.Equal(t, "true", fromGRPC.Details[apperr.DetailUserFacing])

	plain, plainApp := stderrors.AsType[*apperr.AppError](wire.FromError(
		connect.NewError(connect.CodeFailedPrecondition, "anything")))
	require.True(t, plainApp)
	assert.Equal(t, safePrecondition, plain.Message)
	assert.NotContains(t, plain.Details, apperr.DetailUserFacing)
}

// TestTransformError_RendersUserFacingMessage tests that a REST caller sees a
// user-facing message as the JSON:API error's detail.
//
// Why this test is important:
//   - REST callers reach the same handlers through the transcoder, which renders the
//     Connect error as a google.rpc.Status; the message must survive that rendering and
//     the LocalizedMessage detail must not break it.
//
// What it tests:
//   - the Status JSON of a user-facing FAILED_PRECONDITION, details included, becomes
//     one JSON:API error with code failed_precondition, status 400 and the message as
//     its detail, with no meta.
func TestTransformError_RendersUserFacingMessage(t *testing.T) {
	t.Parallel()

	cerr := connectErrorOf(t,
		rpc.ToConnectError(apperr.WithSink(context.Background()), userFacingRefusal()))

	details := make([]*anypb.Any, 0, len(cerr.Details()))
	for _, detail := range cerr.Details() {
		details = append(details, connectproto.ErrorDetailToAny(detail))
	}

	rendered := status.New(codes.Code(cerr.Code()), cerr.Message()).Proto()

	rendered.Details = details

	body, err := protojson.Marshal(rendered)
	require.NoError(t, err)

	errObj := firstErrorObject(t, codec.TransformError(http.StatusBadRequest, body))
	assert.Equal(t, "failed_precondition", errObj["code"])
	assert.Equal(t, "400", errObj[textStatus])
	assert.Equal(t, refusalText, errObj["detail"])
	assert.NotContains(t, errObj, textMeta)
}
