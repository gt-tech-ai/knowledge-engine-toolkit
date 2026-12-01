package chartspec

import (
	"slices"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/listquery"
)

// PaneKey identifies one pane: the Key-joined row tuple and column tuple
// ("team,model" / "sum(tokens_in)"); an empty shelf contributes "".
type PaneKey struct {
	// Row is the row tuple's field keys, comma-joined.
	Row string
	// Column is the column tuple's field keys, comma-joined.
	Column string
}

// Plan is a compiled spec: the one AggregateQuery the store runs, the panes in
// row-major order, and the mark of each pane. Query.OrgID is left empty; the
// caller sets the verified tenant.
type Plan struct {
	// Marks is the mark drawn in each pane.
	Marks map[PaneKey]types.Mark
	// Panes are the pane keys, rows outer, columns inner.
	Panes []PaneKey
	// Filter is the spec's filter tree, the population Shape counts against; nil
	// means every observation.
	Filter *types.FilterNode
	// Polarity is the sign of a colour-dimension value, set for a diverging stack
	// and nil otherwise.
	Polarity func(value string) (int8, bool)
	// Stack is how Shape lays a group's values end to end.
	Stack types.Stack
	// Reduce is the privacy floor and share Shape applies; its zero value does
	// neither.
	Reduce types.Reduce
	// Derived is each derived ref's parsed expression, keyed by its FieldRef.Key (the
	// expression text): a reducer evaluates it over a row's aggregates after the
	// group-by. Empty when the spec has no derived ref.
	Derived map[string]Expr
	// Query is the store query answering every pane.
	Query types.AggregateQuery
}

// Compile turns a parsed spec into its Plan: the pane table is rows × columns of
// the normalized shelves; the query groups by every shelf dimension (and the time
// field) plus Detail and encoded dimensions, computes every shelf and encoded
// measure, and carries the filter, range, grain and sort. A derived ref is not a
// store column: the query fetches each of its aggregate inputs once (deduplicated with
// the other measures by Key), and Plan.Derived carries its parsed expression for the
// reducer. Each pane's mark is the spec's Mark or the inference O×O→text, O×Q→bar,
// T×Q→line, Q×Q→point, a derived ref counting as quantitative. A cube
// mismatch, a cube without Fields, an undeclared grain, a count_distinct measure
// (which additive partials cannot answer), a cell mark without dimension shelves and a
// measure colour, a diverging stack whose colour dimension declares no valid polarity,
// or a sort key the query neither groups
// by nor computes is CodeInvalidInput. The cube is the listquery.Schema that list
// endpoints use too.
// spec must not be nil.
func Compile(specRef *types.ChartSpec, cube listquery.Schema) (Plan, error) {
	spec := *specRef

	err := checkCube(&spec, &cube)
	if err != nil {
		return Plan{}, err
	}

	rows, cols := Normalize(spec.Rows), Normalize(spec.Columns)

	err = checkShaping(&spec, &cube, rows, cols)
	if err != nil {
		return Plan{}, err
	}

	query, derived, err := aggregateQuery(&spec, rows, cols)
	if err != nil {
		return Plan{}, err
	}

	plan := Plan{
		Query:    query,
		Derived:  derived,
		Marks:    make(map[PaneKey]types.Mark, len(rows)*len(cols)),
		Panes:    nil,
		Filter:   spec.FilterTree,
		Polarity: polarityOf(&spec, &cube),
		Stack:    spec.Stack,
		Reduce:   reduceOf(&spec),
	}
	for _, r := range rows {
		addRowPanes(&plan, r, cols, spec.Mark, cube.Fields)
	}

	return plan, nil
}

// reduceOf is the spec's Reduce, or the zero value when it has none.
func reduceOf(spec *types.ChartSpec) types.Reduce {
	if spec.Reduce == nil {
		return types.Reduce{Percent: types.PercentNone, MinCell: 0}
	}

	return *spec.Reduce
}

// polarityOf resolves the sign lookup of a diverging stack's colour dimension; any
// other spec has none. checkShaping has already proved the field declares one.
func polarityOf(
	spec *types.ChartSpec,
	cube *listquery.Schema,
) func(value string) (int8, bool) {
	if spec.Stack != types.StackDiverging || spec.Encodings.Color == nil {
		return nil
	}

	field, ok := cube.Fields.Lookup(spec.Encodings.Color.Name)
	if !ok {
		return nil
	}

	return field.Polarity
}

// checkCube rejects a spec the cube cannot answer.
func checkCube(spec *types.ChartSpec, cube *listquery.Schema) error {
	if cube.Fields == nil {
		return invalid("cube " + cube.Name + " has no field allow-list")
	}

	if spec.Cube != cube.Name {
		return invalid("spec cube " + spec.Cube + " does not match " + cube.Name)
	}

	if spec.Grain != "" && len(cube.Grains) > 0 &&
		!slices.Contains(cube.Grains, spec.Grain) {
		return invalid(
			"cube " + cube.Name + " is not rolled up at grain " + string(spec.Grain),
		)
	}

	return nil
}

// addRowPanes adds one pane per column of row r, each with its mark.
func addRowPanes(
	plan *Plan,
	tuple Tuple,
	cols []Tuple,
	mark types.Mark,
	fields *listquery.Map,
) {
	for _, c := range cols {
		key := PaneKey{Row: tupleKey(tuple), Column: tupleKey(c)}

		plan.Panes = append(plan.Panes, key)
		plan.Marks[key] = markFor(mark, kindOf(tuple, fields), kindOf(c, fields))
	}
}

// aggregateQuery derives the group-by and measure lists of the spec's one query, and
// the parsed derived expressions by Key, and checks that every sort key is one of the
// group-by or measure keys.
func aggregateQuery(
	specRef *types.ChartSpec,
	rows, cols []Tuple,
) (types.AggregateQuery, map[string]Expr, error) {
	spec := *specRef

	currentQueryBuilder := queryBuilder{
		query: types.AggregateQuery{
			Cube:        spec.Cube,
			Filter:      spec.Filter,
			TimeRange:   spec.TimeRange,
			Grain:       spec.Grain,
			Sort:        spec.Sort,
			OrgID:       "",
			GroupBy:     nil,
			Measures:    nil,
			ResumeToken: nil,
			Limit:       0,
		},
		seenMeasure: map[string]bool{},
		derived:     map[string]Expr{},
	}

	for _, ref := range queryRefs(&spec, rows, cols) {
		err := currentQueryBuilder.add(ref)
		if err != nil {
			return types.AggregateQuery{}, nil, err
		}
	}

	for _, o := range spec.Sort {
		if !slices.Contains(currentQueryBuilder.query.GroupBy, o.Field) &&
			!currentQueryBuilder.seenMeasure[o.Field] {
			return types.AggregateQuery{}, nil, invalid(
				"sort key " + o.Field + " is neither grouped by nor computed",
			)
		}
	}

	return currentQueryBuilder.query, currentQueryBuilder.derived, nil
}

// queryBuilder accumulates the group-by and measure lists of a query.
type queryBuilder struct {
	// seenMeasure holds the measure keys already added.
	seenMeasure map[string]bool

	// derived holds each derived ref's parsed expression by Key.
	derived map[string]Expr

	// query is the query built so far.
	query types.AggregateQuery
}

// add files ref as a group-by or a measure, once each; count_distinct is rejected. A
// derived ref adds its inputs instead (see addDerived).
func (b *queryBuilder) add(ref types.FieldRef) error {
	if ref.IsDerived() {
		return b.addDerived(ref)
	}

	if ref.Agg == types.AggNone {
		if !slices.Contains(b.query.GroupBy, ref.Name) {
			b.query.GroupBy = append(b.query.GroupBy, ref.Name)
		}

		return nil
	}

	if ref.Agg == types.AggCountDistinct {
		return invalid("count_distinct is not answerable from additive partials")
	}

	if !b.seenMeasure[ref.Key()] {
		b.seenMeasure[ref.Key()] = true
		b.query.Measures = append(
			b.query.Measures,
			types.MeasureRef{Name: ref.Name, Agg: ref.Agg},
		)
	}

	return nil
}

// addDerived adds each aggregate input of a derived ref as a measure, deduplicated with
// every other measure by Key, and records the parsed expression under the ref's Key.
// The derived ref itself is not a store column: the reducer computes it after the
// group-by, so it is neither a measure nor a sort key of the query.
func (b *queryBuilder) addDerived(ref types.FieldRef) error {
	expr, err := ParseExpr(ref.Expr)
	if err != nil {
		return err
	}

	for _, input := range expr.Refs() {
		err := b.add(input)
		if err != nil {
			return err
		}
	}

	b.derived[ref.Key()] = expr

	return nil
}

// queryRefs lists every field the query touches: shelves, detail, then encodings.
func queryRefs(spec *types.ChartSpec, rows, cols []Tuple) []types.FieldRef {
	var refs []types.FieldRef

	for _, t := range slices.Concat(rows, cols) {
		refs = append(refs, t.Fields...)
	}

	return append(append(refs, spec.Detail...), spec.Encodings.Fields()...)
}

// tupleKey comma-joins a tuple's field keys.
func tupleKey(t Tuple) string {
	keys := make([]string, 0, len(t.Fields))
	for _, f := range t.Fields {
		keys = append(keys, f.Key())
	}

	return strings.Join(keys, ",")
}
