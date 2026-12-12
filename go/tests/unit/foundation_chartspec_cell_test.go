package unit_test

import (
	"context"
	"slices"
	"strconv"
	"testing"
	"testing/quick"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/chartspec"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

const (
	// cellTestCube is the cube name the population count is asked about.
	cellTestCube = "cell_cube"
	// cellTestMin is the privacy floor the cases run under.
	cellTestMin = int64(5)
	// cellTestSmall is a cell count below the floor.
	cellTestSmall = int64(3)
	// cellTestMid is a cell count above the floor.
	cellTestMid = int64(10)
	// cellTestLarge is a second cell count above the floor.
	cellTestLarge = int64(30)
	// cellTestPopulation is a population above the floor.
	cellTestPopulation = int64(100)
	// cellTestSmallPopulation is a population below the floor.
	cellTestSmallPopulation = int64(4)
	// cellTestTolerance is the float comparison slack.
	cellTestTolerance = 1e-9
	// cellTestShareLow is the share a quarter of the visible total makes.
	cellTestShareLow = 0.25
	// cellTestShareHigh is the share three quarters of the visible total makes.
	cellTestShareHigh = 0.75
	// cellTestValueLow is the value of the cell backed by cellTestMid.
	cellTestValueLow = 10.0
	// cellTestValueHigh is the value of the cell backed by cellTestLarge.
	cellTestValueHigh = 30.0
	// cellTestValueSmall is the value of the cell backed by cellTestSmall.
	cellTestValueSmall = 3.0
	// cellTestSMB is the small-business segment row of the complement table.
	cellTestSMB = "smb"
	// cellTestEnt is the enterprise segment row of the complement table.
	cellTestEnt = "ent"
	// cellTestPromoter is the promoter band column of the complement table.
	cellTestPromoter = "promoter"
	// cellTestDetractor is the detractor band column of the complement table.
	cellTestDetractor = "detractor"
	// cellTestPassive is the passive band column of the complement table.
	cellTestPassive = "passive"
	// cellTestSMBPromoters is the smallest visible count of the smb row.
	cellTestSMBPromoters = int64(6)
	// cellTestSMBDetractors is the one count of the smb row under the floor.
	cellTestSMBDetractors = int64(2)
	// cellTestSMBPassives is the largest count of the smb row.
	cellTestSMBPassives = int64(8)
	// cellTestEntPromoters is an enterprise count above the floor.
	cellTestEntPromoters = int64(9)
	// cellTestEntDetractors is a second enterprise count above the floor.
	cellTestEntDetractors = int64(7)
	// cellTestRuns is how many random panes the complement property checks.
	cellTestRuns = 200
	// cellTestRows is how many rows a random pane spreads its cells over.
	cellTestRows = 4
	// cellTestCounts bounds a random cell's count, so about a third fall under the floor.
	cellTestCounts = 16
)

// cellRow builds one cell with the given key, value and backing count.
func cellRow(key string, value float64, count int64) chartspec.Cell {
	return fixtures.Build(func(row *chartspec.Cell) {
		row.Key = []string{key}
		row.Value = value
		row.Count = count
	})
}

// cellRows is the three-cell input the cases share: one cell under the floor, two over.
func cellRows() []chartspec.Cell {
	return []chartspec.Cell{
		cellRow("a", cellTestValueSmall, cellTestSmall),
		cellRow("b", cellTestValueLow, cellTestMid),
		cellRow("c", cellTestValueHigh, cellTestLarge),
	}
}

// cellPolicy builds a MinCellPolicy over the mock with the shared floor.
func cellPolicy(counts interfaces.CountSource) chartspec.MinCellPolicy {
	return fixtures.Build(func(row *chartspec.MinCellPolicy) {
		row.Count = counts
		row.Min = cellTestMin
	})
}

// TestChartspecCell_MinCellSuppressesSmallCells tests chartspec.ApplyMinCell.
//
// Why this test is important:
//   - A cell backed by a handful of observations can single out the people behind
//     it; the floor is the privacy promise a chart makes, so a small cell must
//     never carry its value out
//
// What it tests:
//   - with counts 3, 10 and 30 under a floor of 5 the 3-cell comes back suppressed
//     with value 0, and so does the 10-cell, the next smallest of the same row, so
//     the 3-cell cannot be backed out of a total; the 30-cell keeps its value; a
//     population of 4, below
//     the floor, is refused as CodeFailedPrecondition; a floor of 5 with no count
//     source is CodeInvalidInput; and a floor of zero leaves every cell visible
//     without asking for the population.
func TestChartspecCell_MinCellSuppressesSmallCells(t *testing.T) {
	t.Parallel()

	ctrl := gomock.NewController(t)
	counts := mocks.NewMockCountSource(ctrl)
	counts.EXPECT().
		Count(gomock.Any(), cellTestCube, nil).
		Return(cellTestPopulation, nil)

	got, err := chartspec.ApplyMinCell(
		context.Background(), cellRows(), cellPolicy(counts), cellTestCube, nil,
	)
	require.NoError(t, err)
	require.Len(t, got, len(cellRows()))
	assert.True(t, got[0].Suppressed)
	assert.InDelta(t, 0, got[0].Value, 0)
	assert.True(t, got[1].Suppressed)
	assert.InDelta(t, 0, got[1].Value, 0)
	assert.False(t, got[2].Suppressed)
	assert.InDelta(t, cellTestValueHigh, got[2].Value, 0)

	small := mocks.NewMockCountSource(ctrl)
	small.EXPECT().
		Count(gomock.Any(), cellTestCube, nil).
		Return(cellTestSmallPopulation, nil)

	_, err = chartspec.ApplyMinCell(
		context.Background(), cellRows(), cellPolicy(small), cellTestCube, nil,
	)
	require.Error(t, err)
	assert.True(t, apperr.Is(err, apperr.CodeFailedPrecondition))

	_, err = chartspec.ApplyMinCell(
		context.Background(), cellRows(), cellPolicy(nil), cellTestCube, nil,
	)
	require.Error(t, err)
	assert.True(t, apperr.Is(err, apperr.CodeInvalidInput))

	off := fixtures.Build(func(row *chartspec.MinCellPolicy) {
		row.Count = nil
		row.Min = 0
	})

	free, err := chartspec.ApplyMinCell(
		context.Background(), cellRows(), off, cellTestCube, nil,
	)
	require.NoError(t, err)
	assert.False(t, free[0].Suppressed)
}

// TestChartspecCell_PercentIgnoresSuppressed tests chartspec.PercentOfTotal.
//
// Why this test is important:
//   - A share is only honest against the cells a reader can see; counting a hidden
//     cell in the denominator would let a reader back out its value from the others
//
// What it tests:
//   - with the 3-cell suppressed, percent of total over values 10 and 30 gives 0.25
//     and 0.75 and leaves the suppressed cell at 0; an all-zero input stays all zero
//     instead of dividing by zero.
func TestChartspecCell_PercentIgnoresSuppressed(t *testing.T) {
	t.Parallel()

	hidden := cellRows()

	hidden[0].Suppressed = true
	hidden[0].Value = 0

	shares := chartspec.PercentOfTotal(hidden)
	require.Len(t, shares, len(hidden))
	assert.InDelta(t, 0, shares[0].Value, 0)
	assert.InDelta(t, cellTestShareLow, shares[1].Value, cellTestTolerance)
	assert.InDelta(t, cellTestShareHigh, shares[2].Value, cellTestTolerance)

	zero := chartspec.PercentOfTotal([]chartspec.Cell{cellRow("z", 0, cellTestMid)})
	assert.InDelta(t, 0, zero[0].Value, 0)
}

// cellPair builds one cell keyed by a row and a column value, its value its count.
func cellPair(row, column string, count int64) chartspec.Cell {
	return fixtures.Build(func(cell *chartspec.Cell) {
		cell.Key = []string{row, column}
		cell.Value = float64(count)
		cell.Count = count
	})
}

// cellFloored marks every cell under the shared floor suppressed with value 0, as
// ApplyMinCell's first pass does.
func cellFloored(cells []chartspec.Cell) []chartspec.Cell {
	for i := range cells {
		if cells[i].Count < cellTestMin {
			cells[i].Suppressed = true
			cells[i].Value = 0
		}
	}

	return cells
}

// cellHidden lists which cells are suppressed, in order.
func cellHidden(cells []chartspec.Cell) []bool {
	hidden := make([]bool, 0, len(cells))
	for _, cell := range cells {
		hidden = append(hidden, cell.Suppressed)
	}

	return hidden
}

// cellComplementCase is one pane Complement runs over and the suppression it ends with.
type cellComplementCase struct {
	// name says what the pane shows.
	name string
	// cells is the pane after the floor's first pass.
	cells []chartspec.Cell
	// hidden is which cells end suppressed.
	hidden []bool
}

// cellComplementCases are the worked panes of the complement table.
func cellComplementCases() []cellComplementCase {
	return []cellComplementCase{{
		name: "one small cell hides the next smallest of its row only",
		cells: cellFloored([]chartspec.Cell{
			cellPair(cellTestSMB, cellTestPromoter, cellTestSMBPromoters),
			cellPair(cellTestSMB, cellTestDetractor, cellTestSMBDetractors),
			cellPair(cellTestSMB, cellTestPassive, cellTestSMBPassives),
			cellPair(cellTestEnt, cellTestPromoter, cellTestEntPromoters),
			cellPair(cellTestEnt, cellTestDetractor, cellTestEntDetractors),
		}),
		hidden: []bool{true, true, false, false, false},
	}, {
		name: "two small cells already hide each other",
		cells: cellFloored([]chartspec.Cell{
			cellPair(cellTestSMB, cellTestPromoter, cellTestSMBDetractors),
			cellPair(cellTestSMB, cellTestDetractor, cellTestSmall),
			cellPair(cellTestSMB, cellTestPassive, cellTestLarge),
		}),
		hidden: []bool{true, true, false},
	}, {
		name: "a tie hides the first of the smallest",
		cells: cellFloored([]chartspec.Cell{
			cellPair(cellTestEnt, cellTestPromoter, cellTestSmall),
			cellPair(cellTestEnt, cellTestDetractor, cellTestEntDetractors),
			cellPair(cellTestEnt, cellTestPassive, cellTestEntDetractors),
		}),
		hidden: []bool{true, true, false},
	}, {
		name: "a row with nothing visible is left alone",
		cells: cellFloored([]chartspec.Cell{
			cellPair(cellTestSMB, cellTestPromoter, cellTestSmall),
		}),
		hidden: []bool{true},
	}, {
		name:   "a one-element key puts the pane in one row",
		cells:  cellFloored(cellRows()),
		hidden: []bool{true, true, false},
	}, {
		name: "a zero-length key is a row of its own",
		cells: cellFloored([]chartspec.Cell{
			{Key: nil, Value: 0, Count: cellTestSmall, Suppressed: false},
			{Key: nil, Value: cellTestValueLow, Count: cellTestMid, Suppressed: false},
		}),
		hidden: []bool{true, false},
	}}
}

// TestChartspecCell_ComplementHidesTheNextSmallest tests chartspec.Complement.
//
// Why this test is important:
//   - A row total is public whenever the other cells of the row are; one hidden cell
//     beside visible ones is then just the total minus the rest, so the floor would
//     protect nothing, which is why complementary suppression hides a second cell
//
// What it tests:
//   - in the smb row (promoter 6, detractor 2, passive 8) under a floor of 5 the
//     detractor and then the promoter, the next smallest, are hidden, while the ent
//     row, with nothing under the floor, is untouched
//   - a row with two small cells hides only those two; a tie hides the first of the
//     smallest; a row with nothing visible stays as it is; a one-element key makes
//     the whole pane one row; a zero-length key is a row of its own
//   - every hidden cell carries value 0, and the input slice is not changed.
func TestChartspecCell_ComplementHidesTheNextSmallest(t *testing.T) {
	t.Parallel()

	for _, pane := range cellComplementCases() {
		before := slices.Clone(pane.cells)
		got := chartspec.Complement(pane.cells)

		assert.Equal(t, pane.hidden, cellHidden(got), pane.name)
		assert.Equal(t, before, pane.cells, pane.name)

		for _, cell := range got {
			if cell.Suppressed {
				assert.InDelta(t, 0, cell.Value, 0, pane.name)
			}
		}
	}
}

// cellRandomPane spreads one cell per raw value over cellTestRows rows, its count the
// value modulo cellTestCounts.
func cellRandomPane(raw []uint16) []chartspec.Cell {
	cells := make([]chartspec.Cell, 0, len(raw))
	for i, r := range raw {
		row := strconv.Itoa(int(r) % cellTestRows)

		cells = append(cells, cellPair(row, strconv.Itoa(i), int64(r)%cellTestCounts))
	}

	return cells
}

// cellNoLoneHidden reports whether no row of cells has exactly one suppressed cell
// beside a visible one.
func cellNoLoneHidden(cells []chartspec.Cell) bool {
	hidden, visible := map[string]int{}, map[string]int{}

	for _, cell := range cells {
		if cell.Suppressed {
			hidden[cell.Key[0]]++
		} else {
			visible[cell.Key[0]]++
		}
	}

	for row, count := range hidden {
		if count == 1 && visible[row] > 0 {
			return false
		}
	}

	return true
}

// TestChartspecCell_ComplementLeavesNoLoneHiddenCell tests chartspec.ApplyMinCell.
//
// Why this test is important:
//   - The worked cases pin the rule; random panes show it holds for any layout of
//     small cells, which is the guarantee a privacy floor has to give
//
// What it tests:
//   - over 200 random panes of up to four rows under a floor of 5, every cell under
//     the floor is hidden, no row ends with exactly one hidden cell beside a visible
//     one, and the input pane is unchanged.
func TestChartspecCell_ComplementLeavesNoLoneHiddenCell(t *testing.T) {
	t.Parallel()

	counts := mocks.NewMockCountSource(gomock.NewController(t))
	counts.EXPECT().
		Count(gomock.Any(), cellTestCube, nil).
		Return(cellTestPopulation, nil).
		AnyTimes()

	holds := func(raw []uint16) bool {
		pane := cellRandomPane(raw)
		before := slices.Clone(pane)

		got, err := chartspec.ApplyMinCell(
			context.Background(), pane, cellPolicy(counts), cellTestCube, nil,
		)
		if err != nil || !slices.EqualFunc(before, pane, cellSame) {
			return false
		}

		return cellSmallHidden(got) && cellNoLoneHidden(got)
	}

	require.NoError(t, quick.Check(holds, fixtures.BuildRef(func(row *quick.Config) {
		row.MaxCount = cellTestRuns
	})))
}

// cellSmallHidden reports whether every cell under the shared floor is suppressed.
func cellSmallHidden(cells []chartspec.Cell) bool {
	for _, cell := range cells {
		if cell.Count < cellTestMin && !cell.Suppressed {
			return false
		}
	}

	return true
}

// cellSame reports whether two cells carry the same key, value, count and flag.
func cellSame(left, right chartspec.Cell) bool {
	return slices.Equal(left.Key, right.Key) && left.Value == right.Value &&
		left.Count == right.Count && left.Suppressed == right.Suppressed
}
