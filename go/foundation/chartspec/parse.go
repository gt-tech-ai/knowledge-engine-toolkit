package chartspec

import (
	"encoding/json"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/listquery"
)

// MaxShelfDepth bounds a shelf expression's nesting (a leaf counts as one level),
// so a crafted deep spec is a clean CodeInvalidInput, not unbounded recursion.
const MaxShelfDepth = 8

// validMark reports whether m is an accepted explicit mark (MarkAuto included).
func validMark(m types.Mark) bool {
	switch m {
	case types.MarkAuto, types.MarkText, types.MarkBar, types.MarkLine,
		types.MarkPoint, types.MarkCell:
		return true
	default:
		return false
	}
}

// validOp reports whether op is an accepted table-algebra operator.
func validOp(op types.AlgebraOp) bool {
	switch op {
	case types.AlgebraCross, types.AlgebraConcat, types.AlgebraNest:
		return true
	default:
		return false
	}
}

// validStack reports whether s is an accepted stack mode (StackNone included).
func validStack(s types.Stack) bool {
	switch s {
	case types.StackNone, types.StackZero, types.StackNormalize, types.StackDiverging:
		return true
	default:
		return false
	}
}

// validateReduce checks the reduce block: a known percent mode and a min_cell that is
// not negative. An absent block is valid.
func validateReduce(reduce *types.Reduce) error {
	if reduce == nil {
		return nil
	}

	if reduce.Percent != types.PercentNone && reduce.Percent != types.PercentOfTotal {
		return invalid("unknown reduce percent " + string(reduce.Percent))
	}

	if reduce.MinCell < 0 {
		return invalid("reduce min_cell must not be negative")
	}

	return nil
}

// invalid builds the CodeInvalidInput error every rejection returns.
func invalid(msg string) error {
	return apperr.New(apperr.CodeInvalidInput, "chartspec: "+msg)
}

// Parse decodes a JSON ChartSpec and validates it against the cube's allow-list m: every
// referenced field must be allow-listed; a measure must carry one of its permitted
// aggregates and a dimension or time field none; detail fields must be dimensions;
// shelves nest at most MaxShelfDepth levels; the grain, mark, time range must be valid; a
// sort key must name a dimension or aggregated measure the spec places (shelves, detail,
// encodings); a nil m is rejected; and the filter tree is compiled with
// listquery.ParseFilter. A shelf leaf or an encoding may instead be a derived measure
// ({"expr": …}, see ParseExpr): its expression must parse and each of its aggregate
// inputs must pass the same measure check; it may not be a detail entry, the color, size
// or shape encoding, or a sort key. Every rejection is CodeInvalidInput.
func Parse(b []byte, fieldMap *listquery.Map) (types.ChartSpec, error) {
	var spec types.ChartSpec

	err := json.Unmarshal(b, &spec)
	if err != nil {
		return types.ChartSpec{}, apperr.Wrap(
			err,
			apperr.CodeOr(err, apperr.CodeInvalidInput),
			"chartspec: invalid JSON",
		)
	}

	return Validate(&spec, fieldMap)
}

// Validate checks an already-decoded spec exactly as Parse checks a JSON one, against
// the cube's allow-list m, and returns it with its filter tree compiled. A caller that
// holds a typed spec (mapped from a proto, say) validates it here rather than encoding
// it to JSON for Parse. Every rejection is CodeInvalidInput.
// spec must not be nil.
func Validate(specRef *types.ChartSpec, m *listquery.Map) (types.ChartSpec, error) {
	spec := *specRef

	err := validateSpec(&spec, m)
	if err != nil {
		return types.ChartSpec{}, err
	}

	return spec, nil
}

// validateSpec checks a decoded spec against m and compiles its filter in place.
func validateSpec(spec *types.ChartSpec, fieldMap *listquery.Map) error {
	err := validateScalars(spec)
	if err != nil {
		return err
	}

	if fieldMap == nil {
		return invalid("cube has no field allow-list")
	}

	keys, err := validateFields(spec, fieldMap)
	if err != nil {
		return err
	}

	for _, o := range spec.Sort {
		if !keys[o.Field] {
			return invalid(
				"sort key " + o.Field + " is not a shelved dimension or aggregated measure",
			)
		}
	}

	return compileFilter(spec, fieldMap)
}

// validateScalars checks the cube, grain, mark, stack, reduce and time range.
func validateScalars(spec *types.ChartSpec) error {
	if spec.Cube == "" {
		return invalid("cube is required")
	}

	if spec.Grain != "" && !ValidGrain(spec.Grain) {
		return invalid("unknown grain " + string(spec.Grain))
	}

	err := validateShaping(spec)
	if err != nil {
		return err
	}

	if tr := spec.TimeRange; !tr.From.IsZero() && !tr.To.IsZero() &&
		!tr.From.Before(tr.To) {
		return invalid("time_range.from must precede time_range.to")
	}

	return nil
}

// validateShaping checks the mark, stack and reduce block.
func validateShaping(spec *types.ChartSpec) error {
	if !validMark(spec.Mark) {
		return invalid("unknown mark " + string(spec.Mark))
	}

	if !validStack(spec.Stack) {
		return invalid("unknown stack " + string(spec.Stack))
	}

	return validateReduce(spec.Reduce)
}

// validateFields checks every field reference (shelves, detail, encodings) and
// returns the set of their Keys, which sort directives may name.
func validateFields(
	spec *types.ChartSpec,
	fieldMap *listquery.Map,
) (map[string]bool, error) {
	keys := map[string]bool{}
	for _, shelf := range []types.Shelf{spec.Rows, spec.Columns} {
		err := validateShelf(shelf, fieldMap, 1, keys)
		if err != nil {
			return nil, err
		}
	}

	err := validateDetail(spec.Detail, fieldMap, keys)
	if err != nil {
		return nil, err
	}

	err = validateEncodings(spec.Encodings, fieldMap, keys)
	if err != nil {
		return nil, err
	}

	return keys, nil
}

// validateEncodings checks every encoding's field reference, refusing a derived
// color, size or shape, and records each Key in keys.
func validateEncodings(
	enc types.Encodings,
	fieldMap *listquery.Map,
	keys map[string]bool,
) error {
	err := validateDerivedChannels(enc)
	if err != nil {
		return err
	}

	for _, ref := range enc.Fields() {
		err := validateRef(ref, fieldMap)
		if err != nil {
			return err
		}

		recordSortKey(keys, ref)
	}

	return nil
}

// recordSortKey marks ref's Key as a valid sort key. A derived ref is skipped: Compile
// computes it after the group-by, so the store query can never sort by it.
func recordSortKey(keys map[string]bool, ref types.FieldRef) {
	if ref.IsDerived() {
		return
	}

	keys[ref.Key()] = true
}

// validateDerivedChannels refuses a derived measure as the color, size or shape
// encoding, which group or scale marks by a field; a derived label is allowed.
func validateDerivedChannels(enc types.Encodings) error {
	for _, ref := range []*types.FieldRef{enc.Color, enc.Size, enc.Shape} {
		if ref != nil && ref.IsDerived() {
			return invalid(
				"derived field " + ref.Expr + " cannot color, size or shape marks",
			)
		}
	}

	return nil
}

// validateDetail checks that each detail field is a declared, unaggregated dimension;
// a derived measure is refused.
func validateDetail(
	detail []types.FieldRef,
	fieldMap *listquery.Map,
	keys map[string]bool,
) error {
	for _, ref := range detail {
		if ref.IsDerived() {
			return invalid("detail field " + ref.Expr + " is derived, not a dimension")
		}

		field, found := fieldMap.Lookup(ref.Name)
		if !found || field.Role == listquery.RoleMeasure || ref.Agg != types.AggNone {
			return invalid("detail field " + ref.Name + " is not a declared dimension")
		}

		keys[ref.Key()] = true
	}

	return nil
}

// compileFilter compiles the spec's filter tree with listquery.ParseFilter into
// Filter — the same core a list endpoint's filter goes through.
func compileFilter(spec *types.ChartSpec, m *listquery.Map) error {
	if spec.FilterTree == nil {
		return nil
	}

	filter, err := listquery.ParseFilter(m, *spec.FilterTree)
	if err != nil {
		return err
	}

	spec.Filter = filter

	return nil
}

// validateShelf walks one shelf expression, bounding its depth and validating
// each leaf; it records every leaf's Key in keys.
func validateShelf(
	algebraExpr *types.AlgebraExpr,
	fieldMap *listquery.Map,
	depth int,
	keys map[string]bool,
) error {
	if algebraExpr == nil {
		return nil
	}

	if depth > MaxShelfDepth {
		return invalid("shelf nesting exceeds max depth")
	}

	if algebraExpr.Field != nil {
		return validateShelfLeaf(algebraExpr, fieldMap, keys)
	}

	return validateShelfOperator(algebraExpr, fieldMap, depth, keys)
}

// validateShelfOperator checks an operator node and walks its operands.
func validateShelfOperator(
	algebraExpr *types.AlgebraExpr,
	fieldMap *listquery.Map,
	depth int,
	keys map[string]bool,
) error {
	if !validOp(algebraExpr.Op) {
		return invalid("unknown shelf operator " + string(algebraExpr.Op))
	}

	if len(algebraExpr.Args) == 0 {
		return invalid("shelf operator " + string(algebraExpr.Op) + " needs operands")
	}

	for _, arg := range algebraExpr.Args {
		if arg == nil {
			return invalid("null shelf operand")
		}

		err := validateShelf(arg, fieldMap, depth+1, keys)
		if err != nil {
			return err
		}
	}

	return nil
}

// validateShelfLeaf checks a field or expression leaf carries no operator and records
// its Key as a sort key unless it is derived (recordSortKey).
func validateShelfLeaf(
	algebraExpr *types.AlgebraExpr,
	fieldMap *listquery.Map,
	keys map[string]bool,
) error {
	if algebraExpr.Op != "" || len(algebraExpr.Args) > 0 {
		return invalid("a shelf node is one of a field, an expression or an operator")
	}

	recordSortKey(keys, *algebraExpr.Field)

	return validateRef(*algebraExpr.Field, fieldMap)
}

// validateRef checks one field reference against m: allow-listed, and aggregated
// iff it is a measure, with a permitted aggregate. A derived measure is checked by
// validateDerived instead.
func validateRef(ref types.FieldRef, m *listquery.Map) error {
	if ref.IsDerived() {
		return validateDerived(ref, m)
	}

	field, ok := m.Lookup(ref.Name)
	if !ok {
		return invalid("unknown field " + ref.Name)
	}

	if field.Role == listquery.RoleMeasure {
		return validateMeasure(ref, &field)
	}

	if ref.Agg != types.AggNone {
		return invalid("aggregate " + string(ref.Agg) + " on non-measure " + ref.Name)
	}

	return nil
}

// validateMeasure checks a measure reference carries an aggregate field permits.
func validateMeasure(ref types.FieldRef, field *listquery.Field) error {
	if ref.Agg == types.AggNone {
		return invalid("measure " + ref.Name + " needs an aggregate")
	}

	if !field.Allows(ref.Agg) {
		return invalid(
			"aggregate " + string(ref.Agg) + " is not permitted on " + ref.Name,
		)
	}

	return nil
}

// validateDerived checks a derived measure against fieldMap: it sets only Expr, the
// text parses (ParseExpr), and every input is a declared measure that permits its
// aggregate.
func validateDerived(ref types.FieldRef, fieldMap *listquery.Map) error {
	if ref.Name != "" || ref.Agg != types.AggNone {
		return invalid("derived field " + ref.Expr + " sets expr only")
	}

	expr, err := ParseExpr(ref.Expr)
	if err != nil {
		return err
	}

	for _, input := range expr.Refs() {
		err := validateDerivedInput(input, ref.Expr, fieldMap)
		if err != nil {
			return err
		}
	}

	return nil
}

// validateDerivedInput checks one input of the derived measure text is a declared
// measure of fieldMap that permits its aggregate.
func validateDerivedInput(
	input types.FieldRef,
	text string,
	fieldMap *listquery.Map,
) error {
	field, ok := fieldMap.Lookup(input.Name)
	if !ok || field.Role != listquery.RoleMeasure {
		return invalid(
			"measure input " + input.Name + " in " + text + " is not a declared measure",
		)
	}

	if !field.Allows(input.Agg) {
		return invalid(
			"aggregate " + string(input.Agg) + " is not permitted on " +
				input.Name + " in " + text,
		)
	}

	return nil
}
