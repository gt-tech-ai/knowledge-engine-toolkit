package unit_test

import (
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	listquerycfg "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/config/schema/listquery"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/listquery"
)

// TestListqueryFacetConfig tests the value-suggestion facet config defaults + validation.
//
// Why this test is important:
//   - The facet row_threshold decides when a suggestion is served from the maintained
//     distinct_values table vs a live DISTINCT, and the reconcile_interval bounds the
//
// facet's staleness window. A zero/negative value would either disable the
//
//	facet silently or (a non-positive interval) stall the reconcile that is the only
//	path removing rename-orphaned values — so Validate must reject them at load time.
//
// What it tests:
//   - DefaultConfig yields the documented defaults (100k threshold, hourly reconcile) and
//     validates; a non-positive threshold or interval is rejected.
func TestListqueryFacetConfig(t *testing.T) {
	t.Parallel()

	def := listquerycfg.DefaultConfig()
	assert.Equal(t, wantRowThreshold, def.Facet.RowThreshold)
	assert.Equal(t, time.Hour, def.Facet.ReconcileInterval)
	require.NoError(t, def.Validate(), "the default facet config must validate")

	badThreshold := listquerycfg.DefaultConfig()

	badThreshold.Facet.RowThreshold = 0
	require.Error(
		t,
		badThreshold.Validate(),
		"a non-positive row_threshold must be rejected",
	)

	badInterval := listquerycfg.DefaultConfig()

	badInterval.Facet.ReconcileInterval = 0
	assert.Error(
		t,
		badInterval.Validate(),
		"a non-positive reconcile_interval must be rejected",
	)
}

// TestListqueryFilterConfig tests the filter config's in/not_in operand cap.
//
// Why this test is important:
//   - The cap bounds how many values one in/not_in clause may carry; a consumer reads it
//     from config into its listquery.Map. The default must equal the parser's own
//     default, and a negative value is a typo that must fail at load, not at query time.
//
// What it tests:
//   - DefaultConfig carries listquery.DefaultMaxInOperands; zero validates (the parser
//     then applies its default); a negative cap is rejected.
func TestListqueryFilterConfig(t *testing.T) {
	t.Parallel()

	def := listquerycfg.DefaultConfig()
	assert.Equal(t, listquery.DefaultMaxInOperands, def.Filter.MaxInOperands)

	unset := listquerycfg.DefaultConfig()

	unset.Filter.MaxInOperands = 0
	require.NoError(t, unset.Validate(), "zero means the parser default")

	negative := listquerycfg.DefaultConfig()

	negative.Filter.MaxInOperands = -1
	assert.Error(t, negative.Validate(), "a negative max_in_operands must be rejected")
}

const (
	// wantRowThreshold is the expected row threshold.
	wantRowThreshold = 100000
)
