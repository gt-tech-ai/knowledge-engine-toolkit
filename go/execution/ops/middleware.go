package ops

import (
	"context"
	"fmt"
	"time"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/decorate"
)

// decorators returns the chain a run of the operation d describes passes through under
// the bound timeout, outermost first: recovery → timeout → logging → code map. Logging
// sits outside the code map, so a logged failure carries the code the caller gets; it is
// skipped when log is nil.
func decorators(
	operationDescriptor *types.OperationDescriptor,
	timeout time.Duration,
	log interfaces.Logger,
) decorate.OpMiddleware {
	// unobserved reports nothing: an operation's timeout is not a resilience series.
	var unobserved decorate.Observer

	mws := []decorate.OpMiddleware{
		decorate.NewRecovery(log, "operation", operationDescriptor.Name),
		decorate.NewTimeout(timeout, unobserved),
	}
	if log != nil {
		mws = append(mws, decorate.NewLogging(log, "operation", operationDescriptor.Name))
	}

	return decorate.Chain(append(mws, codeMap(operationDescriptor.Name, timeout))...)
}

// codeMap classifies a failed run by its context: past the deadline is CodeTimeout
// naming the operation and the bound it ran under, a cancelled context is
// CodeCanceled, and any other error passes through with its own code, so a front-end's
// exit codes don't shift.
func codeMap(name string, timeout time.Duration) decorate.OpMiddleware {
	return decorate.MiddlewareFunc(
		func(ctx context.Context, _ string, next func(context.Context) error) error {
			err := next(ctx)
			if err == nil {
				return nil
			}

			switch {
			case apperr.StdIs(ctx.Err(), context.DeadlineExceeded):
				return apperr.Wrap(err, apperr.CodeTimeout, fmt.Sprintf(
					"operation %s exceeded its %s timeout",
					name,
					timeout,
				))
			case apperr.StdIs(ctx.Err(), context.Canceled):
				return apperr.Wrap(err, apperr.CodeCanceled, fmt.Sprintf(
					"operation %s was canceled", name,
				))
			}

			return err
		},
	)
}
