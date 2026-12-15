package messaging

import (
	"context"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/client"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/messaging/memory"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/messaging/sqs"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
)

// redriveOp is the client-tier name suffix of a redriver ("<name>.redrive").
const redriveOp = ".redrive"

// RedriverDeps carries a dead-letter redriver's collaborators: the messaging Deps (its
// decorations, and the Broker a KindMemory redriver moves between) and the SQS seam.
// It is apart from Deps so the publisher and consumer factories, which take Deps by
// value, do not carry a seam they never use.
type RedriverDeps struct {
	Deps

	// RedriveAPI replaces the SQS SDK client a KindSQS redriver builds from Config.SQS.
	RedriveAPI sqs.RedriveAPI
}

// redriverConfig is the SQS redriver's config: cfg's connection and redrive tuning,
// over deps.RedriveAPI when injected.
func redriverConfig(cfg *Config, deps *RedriverDeps) *sqs.RedriverConfig {
	return &sqs.RedriverConfig{
		API:             deps.RedriveAPI,
		AWSRegion:       cfg.SQS.Region,
		Endpoint:        cfg.SQS.Endpoint,
		AccessKeyID:     cfg.SQS.AccessKeyID,
		SecretAccessKey: cfg.SQS.SecretAccessKey,
		MaxPerSecond:    cfg.Redrive.MaxPerSecond,
		PollInterval:    cfg.Redrive.PollInterval,
		Timeout:         cfg.Redrive.Timeout,
	}
}

// redrivers is the redriver backend table. Redis has no dead-letter queue, so it is
// not offered; asking for it is CodeInvalidInput like any unknown kind. wait is the
// longest a redrive may wait, which the client tier's timeout is raised to cover.
func redrivers(
	wait client.Option,
) client.Kinds[Config, *RedriverDeps, interfaces.DeadLetterRedriver] {
	return client.Kinds[Config, *RedriverDeps, interfaces.DeadLetterRedriver]{
		Family:   family,
		Default:  KindMemory,
		Decorate: DecorateRedriver,
		Options:  []client.Option{wait},
		Backends: map[client.Kind]client.Backend[
			Config, *RedriverDeps, interfaces.DeadLetterRedriver,
		]{
			KindMemory: func(
				_ context.Context, _ Config, deps *RedriverDeps,
			) (interfaces.DeadLetterRedriver, error) {
				return memory.NewRedriver(broker(deps.Deps)), nil
			},
			KindSQS: func(
				ctx context.Context, cfg Config, deps *RedriverDeps,
			) (interfaces.DeadLetterRedriver, error) {
				return sqs.NewRedriver(ctx, redriverConfig(&cfg, deps))
			},
		},
		AtMostOnce: nil,
	}
}

// NewRedriverFromConfig builds the dead-letter redriver cfg.Kind selects (memory by
// default, or SQS), decorated as the client "<name>.redrive" with its per-operation
// timeout raised to the redrive's own wait plus one poll. ctx bounds the SQS kind's AWS
// config load. Redis and an unknown kind are CodeInvalidInput.
// cfg and deps must not be nil.
func NewRedriverFromConfig(
	ctx context.Context,
	cfg *Config,
	deps *RedriverDeps,
) (interfaces.DeadLetterRedriver, error) {
	wait := redriverConfig(cfg, deps).Wait()

	return redrivers(client.MinTimeout(wait)).Build(
		ctx, cfg.Kind, *cfg, deps, deps.Decorations, name(cfg)+redriveOp,
	)
}
