package llm

import (
	"context"

	"go.opentelemetry.io/otel/attribute"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/tracer"
)

// The gen_ai.provider.name values each kind reports, and the operation every call is.
// aws.bedrock is a well-known value of the OpenTelemetry GenAI semantic conventions;
// ollama and stub are custom values, which the open enum allows.
const (
	// ProviderBedrock is KindBedrock's provider name.
	ProviderBedrock = "aws.bedrock"

	// ProviderOllama is KindOllama's provider name.
	ProviderOllama = "ollama"

	// ProviderStub is KindStub's provider name.
	ProviderStub = "stub"

	// OperationChat is the gen_ai.operation.name of a Complete call.
	OperationChat = "chat"
)

// The GenAI span attribute keys the enricher sets.
const (
	attrOperation     = attribute.Key("gen_ai.operation.name")
	attrProvider      = attribute.Key("gen_ai.provider.name")
	attrRequestModel  = attribute.Key("gen_ai.request.model")
	attrResponseModel = attribute.Key("gen_ai.response.model")
	attrInputTokens   = attribute.Key("gen_ai.usage.input_tokens")
	attrOutputTokens  = attribute.Key("gen_ai.usage.output_tokens")
)

// genAI stamps the OpenTelemetry GenAI attributes of each call on the active span. It
// opens no span of its own: it sits inside the client tier, so the span it stamps is
// the tier's span for the call.
type genAI struct {
	// base is the backend.
	base interfaces.LLMClient

	// provider is the gen_ai.provider.name value.
	provider string

	// model is the configured model, the request model when a request names none.
	model string
}

// Compile-time assertion that genAI satisfies LLMClient.
var _ interfaces.LLMClient = (*genAI)(nil)

// withGenAI wraps base so each call stamps the GenAI attributes for provider; model is
// the configured default model.
func withGenAI(base interfaces.LLMClient, provider, model string) interfaces.LLMClient {
	return &genAI{base: base, provider: provider, model: model}
}

// Complete stamps gen_ai.operation.name, gen_ai.provider.name and gen_ai.request.model
// before the call, so a failed call still carries them, then calls the backend and, on
// success, stamps gen_ai.response.model and the token usage. No finish reason is
// stamped: types.Completion carries none.
func (g *genAI) Complete(
	ctx context.Context,
	req types.CompletionRequest,
) (types.Completion, error) {
	requested := req.Model
	if requested == "" {
		requested = g.model
	}

	tracer.Annotate(ctx,
		attrOperation.String(OperationChat),
		attrProvider.String(g.provider),
		attrRequestModel.String(requested),
	)

	got, err := g.base.Complete(ctx, req)
	if err != nil {
		return got, err
	}

	tracer.Annotate(ctx,
		attrResponseModel.String(got.Model),
		attrInputTokens.Int(got.InputTokens),
		attrOutputTokens.Int(got.OutputTokens),
	)

	return got, nil
}
