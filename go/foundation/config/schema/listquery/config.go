// Package listquery is the config surface for the list-query platform: the
// value-suggestion facet's row threshold above which a facet-eligible field is served
// from the maintained distinct_values table instead of a live DISTINCT, the interval at
// which the reconcile job recomputes refcounts, and the filter parser's in/not_in operand
// cap. Pure data (mirrors infra/S3Config), read by the suggest routing (threshold), the
// reconcile job (interval) and the code that builds a resource's filter allow-list (cap).
package listquery

import (
	"time"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

// defaultConfigRowThreshold is the default RowThreshold of Config.
const defaultConfigRowThreshold = 100000

// defaultConfigMaxInOperands is the default MaxInOperands of FilterConfig; it mirrors
// the parser's own default (foundation/listquery.DefaultMaxInOperands).
const defaultConfigMaxInOperands = 1000

// Config groups the list-query platform's tunable knobs under the "listquery" key.
type Config struct {
	// Facet tunes the value-suggestion facet (listquery.facet.*).
	Facet FacetConfig `mapstructure:"facet"`

	// Filter tunes the filter parser (listquery.filter.*).
	Filter FilterConfig `mapstructure:"filter"`
}

// FilterConfig tunes the filter parser.
type FilterConfig struct {
	// MaxInOperands is the most values one in/not_in clause may carry; a longer array is
	// refused as INVALID_INPUT before it reaches a query. A consumer passes it to its
	// filter allow-list (listquery.Map.WithMaxInOperands); zero means the parser's
	// default.
	MaxInOperands int `mapstructure:"max_in_operands"`
}

// FacetConfig tunes the access-partitioned suggestion facet.
type FacetConfig struct {
	// ReconcileInterval is how often the reconcile job recomputes facet refcounts from
	// the fact table, correcting incremental drift (and the only path that removes a
	// rename-orphaned value). It bounds the facet's worst-case staleness window.
	ReconcileInterval time.Duration `mapstructure:"reconcile_interval"`

	// RowThreshold is the fact-row count, within one access scope, above which a
	// facet-eligible field is served from the distinct_values facet; at or below it the
	// suggest uses a live scoped DISTINCT. It trades facet-maintenance cost for read
	// speed on large scopes.
	RowThreshold int `mapstructure:"row_threshold"`
}

// DefaultConfig returns the defaults: a 100k-row facet threshold (below which live
// DISTINCT is cheap enough), an hourly reconcile and a 1000-value in/not_in cap.
func DefaultConfig() Config {
	return Config{
		Facet: FacetConfig{
			RowThreshold:      defaultConfigRowThreshold,
			ReconcileInterval: time.Hour,
		},
		Filter: FilterConfig{MaxInOperands: defaultConfigMaxInOperands},
	}
}

// Validate rejects a non-positive threshold or interval and a negative in/not_in cap.
func (c Config) Validate() error {
	if c.Facet.RowThreshold < 1 {
		return apperr.InvalidInput("listquery.facet.row_threshold must be >= 1")
	}

	if c.Facet.ReconcileInterval <= 0 {
		return apperr.InvalidInput("listquery.facet.reconcile_interval must be > 0")
	}

	if c.Filter.MaxInOperands < 0 {
		return apperr.InvalidInput("listquery.filter.max_in_operands must be >= 0")
	}

	return nil
}
