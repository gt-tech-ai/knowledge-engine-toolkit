package unit_test

import (
	"context"
	"net/http"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/otel/attribute"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/llm"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/decorate"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

// genAICall runs one Complete of client inside a recorded SDK span and returns that
// span's attributes and the call's error.
func genAICall(
	t *testing.T, client interfaces.LLMClient,
) (map[attribute.Key]attribute.Value, error) {
	t.Helper()

	provider, recorder := recordingProvider(t)

	ctx, span := provider.Tracer("genai").Start(context.Background(), "complete")
	_, err := client.Complete(ctx, llmRequest())

	span.End()

	ended := recorder.Ended()
	require.Len(t, ended, 1)

	return spanAttributes(ended[0]), err
}

// TestLLM_GenAIStampsTheModelSpan tests that every kind stamps the OpenTelemetry GenAI
// attributes on the call's span.
//
// Why this test is important:
//   - Trace explorers and cost panels group model calls by provider and model; a kind
//     that stamps nothing, or a failed call without its provider, is invisible there.
//
// What it tests:
//   - The stub, ollama (mocked HTTPDoer) and bedrock (mocked Converse) kinds stamp
//     gen_ai.operation.name "chat", their gen_ai.provider.name, gen_ai.request.model,
//     gen_ai.response.model and the input and output token counts.
//   - An ollama call answered 500 still carries the operation, provider and request
//     model, and no response model.
//   - No span carries the deprecated gen_ai.system.
func TestLLM_GenAIStampsTheModelSpan(t *testing.T) {
	t.Parallel()

	ok := func() *mocks.MockHTTPDoer {
		doer := mocks.NewMockHTTPDoer(gomock.NewController(t))
		doer.EXPECT().Do(gomock.Any()).Return(promResponse(http.StatusOK,
			`{"model":"`+llmModel+`","message":{"role":"assistant","content":"`+
				llmReply+`"},"done":true,"prompt_eval_count":12,"eval_count":3}`), nil)

		return doer
	}

	converse := mocks.NewMockLLMConverseAPI(gomock.NewController(t))
	converse.EXPECT().Converse(gomock.Any(), gomock.Any()).Return(bedrockReply(), nil)

	stubCfg := llm.DefaultConfig()

	cases := []struct {
		name, provider string
		cfg            *llm.Config
		deps           llm.Deps
		inTokens       int64
		outTokens      int64
	}{
		{"stub", llm.ProviderStub, &stubCfg, stdx.Zero[llm.Deps](), 0, 0},
		{
			"ollama", llm.ProviderOllama, ollamaConfig(),
			llmDeps(func(row *llm.Deps) { row.Doer = ok() }),
			llmInputTokens, llmOutputTokens,
		},
		{
			"bedrock", llm.ProviderBedrock, bedrockConfig(),
			llmDeps(func(row *llm.Deps) { row.Converse = converse }),
			llmInputTokens, llmOutputTokens,
		},
	}

	for _, tc := range cases {
		client, err := llm.NewFromConfig(t.Context(), tc.cfg, tc.deps)
		require.NoError(t, err, tc.name)

		attrs, err := genAICall(t, client)
		require.NoError(t, err, tc.name)
		assert.Equal(t, llm.OperationChat, attrs["gen_ai.operation.name"].AsString(), tc.name)
		assert.Equal(t, tc.provider, attrs["gen_ai.provider.name"].AsString(), tc.name)
		assert.Equal(t, llmModel, attrs["gen_ai.request.model"].AsString(), tc.name)
		assert.Equal(t, llmModel, attrs["gen_ai.response.model"].AsString(), tc.name)
		assert.Equal(t, tc.inTokens, attrs["gen_ai.usage.input_tokens"].AsInt64(), tc.name)
		assert.Equal(t, tc.outTokens, attrs["gen_ai.usage.output_tokens"].AsInt64(), tc.name)
		assert.NotContains(t, attrs, attribute.Key("gen_ai.system"), tc.name)
	}

	attrs, err := genAICall(t, ollamaFailing(t, nil, http.StatusInternalServerError))
	require.Error(t, err)
	assert.Equal(t, llm.OperationChat, attrs["gen_ai.operation.name"].AsString())
	assert.Equal(t, llm.ProviderOllama, attrs["gen_ai.provider.name"].AsString())
	assert.Equal(t, llmModel, attrs["gen_ai.request.model"].AsString())
	assert.NotContains(t, attrs, attribute.Key("gen_ai.response.model"))
	assert.NotContains(t, attrs, attribute.Key("gen_ai.system"))
}

// genAITierTracer is a mocked tier tracer whose Start opens a span of provider under
// the name the tier gives it; the returned span's End ends that SDK span.
func genAITierTracer(
	ctrl *gomock.Controller, provider *sdktrace.TracerProvider,
) *mocks.MockTracer {
	tier := mocks.NewMockTracer(ctrl)

	tier.EXPECT().Start(gomock.Any(), gomock.Any(), gomock.Any()).DoAndReturn(
		func(
			ctx context.Context, name string, _ ...interfaces.SpanOption,
		) (context.Context, interfaces.Span) {
			ctx, opened := provider.Tracer("tier").Start(ctx, name)
			span := mocks.NewMockSpan(ctrl)

			span.EXPECT().SetAttribute(gomock.Any(), gomock.Any()).AnyTimes()
			span.EXPECT().RecordError(gomock.Any()).AnyTimes()
			span.EXPECT().SetStatus(gomock.Any(), gomock.Any()).AnyTimes()
			span.EXPECT().End().Do(func() { opened.End() })

			return ctx, span
		})

	return tier
}

// TestLLM_GenAIStampsTheTiersSpan tests that the enricher stamps the span the client
// tier opens for the call.
//
// Why this test is important:
//   - The enricher opens no span and sits inside the tier; built outside it, it would
//     stamp the caller's span, and the tier's "<name>.complete" span that trace
//     explorers group model calls by would carry no provider or model.
//
// What it tests:
//   - A stub client whose tier tracer opens a recorded SDK span records one span,
//     "llm.complete", carrying gen_ai.provider.name "stub" and gen_ai.operation.name
//     "chat".
func TestLLM_GenAIStampsTheTiersSpan(t *testing.T) {
	t.Parallel()

	provider, recorder := recordingProvider(t)
	tier := genAITierTracer(gomock.NewController(t), provider)
	stubCfg := llm.DefaultConfig()
	deps := llmDeps(func(row *llm.Deps) {
		row.Decorations = decorate.Fixed(fixtures.BuildRef(func(dec *decorate.Deps) {
			dec.Tracer = tier
		}))
	})

	client, err := llm.NewFromConfig(t.Context(), &stubCfg, deps)
	require.NoError(t, err)

	_, err = client.Complete(t.Context(), llmRequest())
	require.NoError(t, err)

	ended := recorder.Ended()
	require.Len(t, ended, 1)
	assert.Equal(t, "llm.complete", ended[0].Name())

	attrs := spanAttributes(ended[0])
	assert.Equal(t, llm.ProviderStub, attrs["gen_ai.provider.name"].AsString())
	assert.Equal(t, llm.OperationChat, attrs["gen_ai.operation.name"].AsString())
}
