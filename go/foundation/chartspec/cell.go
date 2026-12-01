package chartspec

import (
	"context"
	"slices"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// Cell is one value a chart draws, with the number of observations behind it.
type Cell struct {
	// Key names the cell: the dimension values that locate it, in shelf order.
	Key []string
	// Value is what the cell shows: an aggregate, or a share after PercentOfTotal.
	Value float64
	// Count is how many observations the value summarises.
	Count int64
	// Suppressed marks a cell hidden by the privacy floor; its Value is zero.
	Suppressed bool
}

// MinCellPolicy is the privacy floor a chart enforces before it shows a cell.
type MinCellPolicy struct {
	// Count reads the population the chart covers; it is required when Min is set.
	Count interfaces.CountSource
	// Min is the fewest observations a cell, and the whole population, may rest on;
	// zero turns the floor off.
	Min int64
}

// ApplyMinCell hides every cell backed by fewer than policy.Min observations,
// setting it Suppressed with value zero, then applies Complement so no hidden cell
// can be backed out of its row's total, and returns the cells in a new slice. A
// population (cube under filter) smaller than the floor is refused whole with
// CodeFailedPrecondition, because every cell of it would be too small to show. A
// floor with no count source is CodeInvalidInput. A floor of zero returns the
// cells unchanged without reading the population.
func ApplyMinCell(
	ctx context.Context,
	cells []Cell,
	policy MinCellPolicy,
	cube string,
	filter *types.FilterNode,
) ([]Cell, error) {
	out := make([]Cell, len(cells))
	copy(out, cells)

	if policy.Min <= 0 {
		return out, nil
	}

	if policy.Count == nil {
		return nil, apperr.New(
			apperr.CodeInvalidInput,
			"chartspec: min_cell needs a count source",
		)
	}

	population, err := policy.Count.Count(ctx, cube, filter)
	if err != nil {
		return nil, apperr.Wrap(
			err,
			apperr.ContextCode(err, apperr.CodeInternal),
			"chartspec: count population",
		)
	}

	if population < policy.Min {
		return nil, apperr.New(
			apperr.CodeFailedPrecondition,
			"chartspec: population is below the minimum cell size",
		)
	}

	for i := range out {
		if out[i].Count < policy.Min {
			out[i].Suppressed = true
			out[i].Value = 0
		}
	}

	complementInPlace(out)

	return out, nil
}

// rowSeparator joins a row's key elements; a NUL cannot appear in a dimension value a
// chart shows, so two different rows never join to the same text.
const rowSeparator = "\x00"

// Complement applies complementary suppression (ADR-0095 A1) and returns the cells in
// a new slice, leaving cells unchanged. A row is the cells whose Key agrees on every
// element but the last, so the caller orders Key with the column last: a one-element
// Key puts the whole pane in one row, and a zero-length Key is a row of its own. In a
// row with exactly one suppressed cell and at least one visible cell, the visible cell
// with the smallest Count (the first, on a tie) is suppressed too, with value zero:
// otherwise the hidden value is the row total minus the visible ones.
func Complement(cells []Cell) []Cell {
	out := slices.Clone(cells)
	complementInPlace(out)

	return out
}

// complementInPlace applies Complement's suppression to cells themselves, for a
// caller (ApplyMinCell) that already owns a copy.
func complementInPlace(cells []Cell) {
	for _, members := range rowsOf(cells) {
		hideNextSmallest(cells, members)
	}
}

// rowsOf groups the indexes of cells by row, in input order within each row; a cell
// with a zero-length Key is a row of one, which Complement never changes, so it is
// left out.
func rowsOf(cells []Cell) map[string][]int {
	rows := map[string][]int{}

	for index, cell := range cells {
		if len(cell.Key) == 0 {
			continue
		}

		row := strings.Join(cell.Key[:len(cell.Key)-1], rowSeparator)

		rows[row] = append(rows[row], index)
	}

	return rows
}

// hideNextSmallest suppresses the smallest visible cell of one row when the row has
// exactly one suppressed cell.
func hideNextSmallest(cells []Cell, members []int) {
	suppressed, smallest := smallestVisible(cells, members)
	if suppressed != 1 || smallest < 0 {
		return
	}

	cells[smallest].Suppressed = true
	cells[smallest].Value = 0
}

// smallestVisible counts the row's suppressed cells and finds the index of its visible
// cell with the smallest Count, the first on a tie, or -1 when none is visible.
func smallestVisible(cells []Cell, members []int) (suppressed, smallest int) {
	smallest = -1

	for _, index := range members {
		if cells[index].Suppressed {
			suppressed++

			continue
		}

		if smallest < 0 || cells[index].Count < cells[smallest].Count {
			smallest = index
		}
	}

	return suppressed, smallest
}

// PercentOfTotal replaces each visible cell's value with its share of the visible
// total and returns the cells in a new slice. Suppressed cells stay at zero and are
// left out of the total, so a hidden cell cannot be backed out of the shares. A
// total of zero leaves every value at zero.
func PercentOfTotal(cells []Cell) []Cell {
	out := make([]Cell, len(cells))
	copy(out, cells)

	var total float64

	for _, c := range out {
		if !c.Suppressed {
			total += c.Value
		}
	}

	for i := range out {
		switch {
		case out[i].Suppressed, total == 0:
			out[i].Value = 0
		default:
			out[i].Value /= total
		}
	}

	return out
}
