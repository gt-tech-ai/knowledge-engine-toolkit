package types

import (
	"fmt"
	"slices"
	"time"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

// TimeoutOverride bounds a run whose boolean input When is true by Timeout instead of
// its descriptor's own Timeout. Like Timeout it is positive: every run stays bounded.
type TimeoutOverride struct {
	// When names the boolean input that selects this bound.
	When string `yaml:"when"`
	// Timeout bounds a run with When true.
	Timeout time.Duration `yaml:"timeout"`
}

// TimeoutFor returns the bound of a run given input: the first TimeoutWhen override
// whose input is true in a *map[string]any input, else Timeout. Any other input (a
// typed one, nil) runs under Timeout.
func (d *OperationDescriptor) TimeoutFor(input any) time.Duration {
	lookup, ok := input.(*map[string]any)
	if !ok || lookup == nil {
		return d.Timeout
	}

	for _, override := range d.TimeoutWhen {
		if on, isBool := (*lookup)[override.When].(bool); isBool && on {
			return override.Timeout
		}
	}

	return d.Timeout
}

// Timeouts returns every bound a run of the operation may get: Timeout, then each
// override's, without repeats.
func (d *OperationDescriptor) Timeouts() []time.Duration {
	bounds := []time.Duration{d.Timeout}

	for _, override := range d.TimeoutWhen {
		if !slices.Contains(bounds, override.Timeout) {
			bounds = append(bounds, override.Timeout)
		}
	}

	return bounds
}

// validateTimeoutWhen rejects an override with no input, a non-positive bound, or an
// input a previous override already keys on.
func (d *OperationDescriptor) validateTimeoutWhen() error {
	seen := make(map[string]bool, len(d.TimeoutWhen))

	for _, override := range d.TimeoutWhen {
		switch {
		case override.When == "":
			return apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
				"operation %q: a timeout_when override names no input", d.Name,
			))
		case override.Timeout <= 0:
			return apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
				"operation %q: timeout_when %q must be positive, got %s",
				d.Name, override.When, override.Timeout,
			))
		case seen[override.When]:
			return apperr.New(apperr.CodeInvalidInput, fmt.Sprintf(
				"operation %q: timeout_when %q is listed twice", d.Name, override.When,
			))
		}

		seen[override.When] = true
	}

	return nil
}
