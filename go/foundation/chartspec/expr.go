package chartspec

import (
	"go/ast"
	"go/parser"
	"go/token"
	"math"
	"slices"
	"strconv"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// MaxExprLen bounds a derived measure's expression text, so a crafted spec is a clean
// CodeInvalidInput rather than an unbounded parse.
const MaxExprLen = 256

// float64Bits is the bit size number literals are parsed at.
const float64Bits = 64

// ExprInput answers one aggregate input of a derived measure for the current row: its
// value, or false when the row has none.
type ExprInput func(ref types.FieldRef) (float64, bool)

// exprEval computes a compiled expression node from its inputs; false means no value.
type exprEval func(input ExprInput) (float64, bool)

// Expr is a parsed derived measure: + - * / over aggregates of one cube's fields
// (sum(a), avg(b), …; never count_distinct) and decimal numbers, evaluated after the
// group-by from the row's own aggregates. Its zero value has no inputs and never
// yields a value.
type Expr struct {
	// eval computes the expression; nil for the zero value.
	eval exprEval
	// refs are the aggregate inputs, deduplicated by Key in first-use order.
	refs []types.FieldRef
}

// ParseExpr parses a derived measure's text. It accepts only binary + - * /, unary + and
// -, parentheses, decimal numbers (no digit separators or hex, octal or binary forms)
// and calls agg(field) of a known aggregate other than count_distinct over a bare
// field name, and needs at least one such call. Empty text,
// text over MaxExprLen, anything else Go's expression grammar allows (a string, an
// index, a comparison, a nested call, …) and a number out of float64 range are
// CodeInvalidInput with a "chartspec: expression:" message; the parser's own message is
// never passed on. Whether each field exists and permits its aggregate is the cube's
// question, answered where the spec is validated.
func ParseExpr(text string) (Expr, error) {
	if text == "" {
		return Expr{eval: nil, refs: nil}, exprInvalid("is empty")
	}

	if len(text) > MaxExprLen {
		return Expr{eval: nil, refs: nil}, exprInvalid(
			"is longer than " + strconv.Itoa(MaxExprLen) + " bytes",
		)
	}

	root, parseErr := parser.ParseExpr(text)
	if parseErr != nil {
		return Expr{
			eval: nil,
			refs: nil,
		}, exprInvalid(
			"is not arithmetic over aggregates",
		)
	}

	compiler := exprCompiler{seen: map[string]bool{}, refs: nil}

	eval, err := compiler.node(root)
	if err != nil {
		return Expr{eval: nil, refs: nil}, err
	}

	if len(compiler.refs) == 0 {
		return Expr{eval: nil, refs: nil}, exprInvalid("names no aggregate")
	}

	return Expr{eval: eval, refs: compiler.refs}, nil
}

// Refs returns the expression's aggregate inputs, each once by Key, in first-use order.
// The slice is a copy.
func (e Expr) Refs() []types.FieldRef {
	return slices.Clone(e.refs)
}

// Eval computes the expression from input. It is (0, false) when an input is missing or
// not finite, a divisor is zero, or the result is not finite: a derived value is either
// a real number or no value, never Inf or NaN.
func (e Expr) Eval(input ExprInput) (float64, bool) {
	if e.eval == nil {
		return 0, false
	}

	return e.eval(input)
}

// exprInvalid builds the CodeInvalidInput error every expression rejection returns.
func exprInvalid(msg string) error {
	return invalid("expression: " + msg)
}

// exprCompiler turns a parsed Go expression into an exprEval, collecting its inputs.
type exprCompiler struct {
	// seen holds the Keys of the inputs already collected.
	seen map[string]bool
	// refs are the inputs collected so far, in first-use order.
	refs []types.FieldRef
}

// node compiles one AST node, refusing every node kind outside the whitelist.
func (c *exprCompiler) node(n ast.Expr) (exprEval, error) {
	switch node := n.(type) {
	case *ast.BinaryExpr:
		return c.binary(node)
	case *ast.ParenExpr:
		return c.node(node.X)
	case *ast.UnaryExpr:
		return c.unary(node)
	case *ast.BasicLit:
		return constant(node)
	case *ast.CallExpr:
		return c.call(node)
	default:
		return nil, exprInvalid("allows only + - * / over aggregates and numbers")
	}
}

// binary compiles a + - * / node.
func (c *exprCompiler) binary(node *ast.BinaryExpr) (exprEval, error) {
	apply, ok := binaryOp(node.Op)
	if !ok {
		return nil, exprInvalid("operator " + node.Op.String() + " is not + - * /")
	}

	left, err := c.node(node.X)
	if err != nil {
		return nil, err
	}

	right, err := c.node(node.Y)
	if err != nil {
		return nil, err
	}

	return func(input ExprInput) (float64, bool) {
		lhs, okLeft := left(input)
		if !okLeft {
			return 0, false
		}

		rhs, okRight := right(input)
		if !okRight {
			return 0, false
		}

		return finite(apply(lhs, rhs))
	}, nil
}

// binaryOp is the arithmetic of operator, or false when it is not + - * /. Division by
// zero yields Inf or NaN, which finite turns into no value.
func binaryOp(operator token.Token) (func(lhs, rhs float64) float64, bool) {
	ops := map[token.Token]func(lhs, rhs float64) float64{
		token.ADD: func(lhs, rhs float64) float64 { return lhs + rhs },
		token.SUB: func(lhs, rhs float64) float64 { return lhs - rhs },
		token.MUL: func(lhs, rhs float64) float64 { return lhs * rhs },
		token.QUO: func(lhs, rhs float64) float64 { return lhs / rhs },
	}
	apply, ok := ops[operator]

	return apply, ok
}

// unary compiles a unary + or - node.
func (c *exprCompiler) unary(node *ast.UnaryExpr) (exprEval, error) {
	if node.Op != token.ADD && node.Op != token.SUB {
		return nil, exprInvalid("operator " + node.Op.String() + " is not + or -")
	}

	inner, err := c.node(node.X)
	if err != nil {
		return nil, err
	}

	if node.Op == token.ADD {
		return inner, nil
	}

	return func(input ExprInput) (float64, bool) {
		v, ok := inner(input)

		return -v, ok
	}, nil
}

// call compiles agg(field) (see callRef); the input is collected once by Key.
func (c *exprCompiler) call(node *ast.CallExpr) (exprEval, error) {
	ref, err := callRef(node)
	if err != nil {
		return nil, err
	}

	if !c.seen[ref.Key()] {
		c.seen[ref.Key()] = true
		c.refs = append(c.refs, ref)
	}

	return func(input ExprInput) (float64, bool) {
		v, ok := input(ref)
		if !ok {
			return 0, false
		}

		return finite(v)
	}, nil
}

// callRef reads agg(field) as the input it names: a known aggregate other than
// count_distinct over one bare field name.
func callRef(node *ast.CallExpr) (types.FieldRef, error) {
	none := types.FieldRef{Name: "", Agg: types.AggNone, Expr: ""}

	callee, isIdent := node.Fun.(*ast.Ident)
	if !isIdent || node.Ellipsis.IsValid() || len(node.Args) != 1 {
		return none, exprInvalid("an aggregate takes exactly one field")
	}

	arg, isField := node.Args[0].(*ast.Ident)
	if !isField {
		return none, exprInvalid("an aggregate's argument is a field name")
	}

	agg := types.Aggregate(callee.Name)
	if agg == types.AggCountDistinct {
		return none, exprInvalid(
			"count_distinct is not answerable from additive partials",
		)
	}

	if !exprAggregate(agg) {
		return none, exprInvalid("unknown aggregate " + callee.Name)
	}

	return types.FieldRef{Name: arg.Name, Agg: agg, Expr: ""}, nil
}

// constant compiles a decimal number literal (digits, an optional fraction and an
// optional exponent); any other literal, a Go-only number form (digit separators, hex,
// hex float, octal or binary prefixes), or a number out of float64 range, is refused.
func constant(lit *ast.BasicLit) (exprEval, error) {
	if lit.Kind != token.INT && lit.Kind != token.FLOAT ||
		strings.ContainsFunc(lit.Value, notDecimalRune) {
		return nil, exprInvalid("allows only decimal numbers as constants")
	}

	v, err := strconv.ParseFloat(lit.Value, float64Bits)
	if err != nil || math.IsInf(v, 0) {
		return nil, exprInvalid("number " + lit.Value + " is not a finite decimal")
	}

	return func(ExprInput) (float64, bool) { return v, true }, nil
}

// notDecimalRune reports whether r cannot appear in a decimal number literal. Within
// a Go INT or FLOAT literal this excludes exactly the separator and prefix forms.
func notDecimalRune(r rune) bool {
	return !strings.ContainsRune("0123456789.eE+-", r)
}

// exprAggregate reports whether agg may appear in an expression: every aggregate except
// none and count_distinct, which additive partials cannot answer.
func exprAggregate(agg types.Aggregate) bool {
	return slices.Contains([]types.Aggregate{
		types.AggSum, types.AggAvg, types.AggMin, types.AggMax, types.AggCount,
		types.AggP50, types.AggP95, types.AggP99,
	}, agg)
}

// finite returns v, or (0, false) when v is Inf or NaN.
func finite(v float64) (float64, bool) {
	if math.IsNaN(v) || math.IsInf(v, 0) {
		return 0, false
	}

	return v, true
}
