package types

// AlgebraOp is a table-algebra operator combining shelf expressions.
type AlgebraOp string

const (
	// AlgebraCross is the Cartesian product of the operands' tuples (×).
	AlgebraCross AlgebraOp = "cross"
	// AlgebraConcat is the union of the operands' tuples (+).
	AlgebraConcat AlgebraOp = "concat"
	// AlgebraNest is the product restricted to combinations present in the data (/).
	AlgebraNest AlgebraOp = "nest"
)

// Aggregate is the aggregation applied to a measure field; the empty value marks
// a dimension (no aggregation).
type Aggregate string

const (
	// AggNone marks a field used as a dimension.
	AggNone Aggregate = ""
	// AggSum is the sum of the measure.
	AggSum Aggregate = "sum"
	// AggAvg is the arithmetic mean of the measure.
	AggAvg Aggregate = "avg"
	// AggMin is the smallest value of the measure.
	AggMin Aggregate = "min"
	// AggMax is the largest value of the measure.
	AggMax Aggregate = "max"
	// AggCount is the number of observations.
	AggCount Aggregate = "count"
	// AggCountDistinct is the number of distinct values.
	AggCountDistinct Aggregate = "count_distinct"
	// AggP50 is the median (from a mergeable sketch).
	AggP50 Aggregate = "p50"
	// AggP95 is the 95th percentile (from a mergeable sketch).
	AggP95 Aggregate = "p95"
	// AggP99 is the 99th percentile (from a mergeable sketch).
	AggP99 Aggregate = "p99"
)

// Grain is the time resolution a query buckets its time axis to.
type Grain string

const (
	// GrainMinute buckets by minute.
	GrainMinute Grain = "minute"
	// GrainHour buckets by hour.
	GrainHour Grain = "hour"
	// GrainDay buckets by UTC day.
	GrainDay Grain = "day"
	// GrainMonth buckets by UTC month.
	GrainMonth Grain = "month"
)

// Mark is how a pane is drawn; the empty value lets the compiler infer it.
type Mark string

const (
	// MarkAuto lets the compiler infer the mark from the pane's field kinds.
	MarkAuto Mark = ""
	// MarkText draws a text table (dimension × dimension).
	MarkText Mark = "text"
	// MarkBar draws bars (dimension × measure).
	MarkBar Mark = "bar"
	// MarkLine draws a line (time × measure).
	MarkLine Mark = "line"
	// MarkPoint draws a scatter (measure × measure).
	MarkPoint Mark = "point"
	// MarkCell draws a grid of cells (dimension × dimension), each coloured by its
	// measure.
	MarkCell Mark = "cell"
)

// FieldRef references one cube field on a shelf, or a measure derived from several. Agg
// is set for a measure and empty for a dimension; Expr, when set, makes the reference a
// derived measure (arithmetic over the same cube's aggregates, parsed by
// chartspec.ParseExpr) and Name and Agg stay empty. Wire form: {"field":"team"},
// {"field":"tokens_in","agg":"sum"} or {"expr":"sum(a) / sum(b)"}.
type FieldRef struct {
	// Name is the cube field name; empty for a derived measure.
	Name string `json:"field,omitempty"`
	// Agg is the aggregation for a measure; empty for a dimension or a derived measure.
	Agg Aggregate `json:"agg,omitempty"`
	// Expr is a derived measure's expression text; empty for a cube field.
	Expr string `json:"expr,omitempty"`
}

// IsDerived reports whether the reference is a derived measure (Expr is set).
func (r FieldRef) IsDerived() bool {
	return r.Expr != ""
}

// Key renders the reference as a stable label: "team", "sum(tokens_in)", or a derived
// measure's expression text verbatim.
func (r FieldRef) Key() string {
	if r.IsDerived() {
		return r.Expr
	}

	if r.Agg == AggNone {
		return r.Name
	}

	return string(r.Agg) + "(" + r.Name + ")"
}

// algebraWire is the JSON shape of an AlgebraExpr (leaf and operator fields flattened).
type algebraWire struct {
	// Op is the operator of an operator node.
	Op AlgebraOp `json:"op,omitempty"`
	// Field is the leaf field name.
	Field string `json:"field,omitempty"`
	// Agg is the leaf's aggregation.
	Agg Aggregate `json:"agg,omitempty"`
	// Expr is a derived-measure leaf's expression text.
	Expr string `json:"expr,omitempty"`
	// Args are the operator's operands.
	Args []*AlgebraExpr `json:"args,omitempty"`
}

// sortWire is the JSON shape of one sort directive.
type sortWire struct {
	// Field is the field (or "agg(field)" key) to sort by.
	Field string `json:"field"`
	// Desc sorts descending.
	Desc bool `json:"desc,omitempty"`
}

// chartSpecWire is the JSON shape of a ChartSpec.
type chartSpecWire struct {
	// TimeRange bounds the observations read.
	TimeRange TimeRange `json:"time_range"`
	// Rows is the rows shelf.
	Rows *AlgebraExpr `json:"rows,omitempty"`
	// Columns is the columns shelf.
	Columns *AlgebraExpr `json:"columns,omitempty"`
	// Encodings maps fields to channels.
	Encodings Encodings `json:"encodings"`
	// Cube names the cube.
	Cube string `json:"cube"`
	// Grain is the time resolution.
	Grain Grain `json:"grain,omitempty"`
	// Mark is the explicit mark.
	Mark Mark `json:"mark,omitempty"`
	// Stack is how a group's values are laid end to end.
	Stack Stack `json:"stack,omitempty"`
	// Reduce hides small cells and turns values into shares.
	Reduce *Reduce `json:"reduce,omitempty"`
	// Filter is the filter tree in the listquery grammar.
	Filter *FilterNode `json:"filter,omitempty"`
	// Detail adds group-by fields.
	Detail []FieldRef `json:"detail,omitempty"`
	// Sort orders the rows.
	Sort []sortWire `json:"sort,omitempty"`
}
