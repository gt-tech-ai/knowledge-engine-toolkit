package errcodes

import (
	"bytes"
	"regexp"
	"strconv"

	"go.yaml.in/yaml/v3"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

// The retry classes a row may declare.
const (
	// retryTransient is a failure a retry may fix.
	retryTransient = "transient"

	// retryPermanent is a failure no retry fixes.
	retryPermanent = "permanent"

	// retryNone is neither: the caller decides (a spent quota, a server fault).
	retryNone = "none"
)

// The log levels a row may declare; an empty level is the error level.
const (
	// levelInfo is an expected refusal, logged at info without a stack.
	levelInfo = "info"

	// levelWarn is a refusal worth noticing, logged at warn without a stack.
	levelWarn = "warn"

	// levelError is a failure, logged at error with a stack.
	levelError = "error"
)

// taxonomy is the decoded source file.
type taxonomy struct {
	// Codes are the rows, in output order.
	Codes []code `yaml:"codes"`
}

// code is one taxonomy row (the source file's header documents each field).
type code struct {
	// Code is the wire value.
	Code string `yaml:"code"`

	// Go is the Go constant's name.
	Go string `yaml:"go"`

	// Doc is a noun phrase saying what the code means.
	Doc string `yaml:"doc"`

	// Note is an optional further sentence.
	Note string `yaml:"note"`

	// GRPC is the gRPC status name.
	GRPC string `yaml:"grpc"`

	// Retry is the retry class: transient, permanent or none.
	Retry string `yaml:"retry"`

	// SafeMessage is the fixed client-safe message; empty means the generic one.
	SafeMessage string `yaml:"safe_message"`

	// LogLevel is the level a refusal carrying the code logs at: info, warn or error;
	// empty means error, and an error-level code logs a stack.
	LogLevel string `yaml:"log_level"`

	// HTTP is the HTTP status.
	HTTP int `yaml:"http"`

	// GRPCNumber is GRPC's status number, resolved by parse.
	GRPCNumber int `yaml:"-"`

	// HideMessage hides the error's own message at the REST edge.
	HideMessage bool `yaml:"hide_message"`

	// FixedClientMessage sends SafeMessage instead of the error's own message at the
	// Python gRPC edge.
	FixedClientMessage bool `yaml:"fixed_client_message"`
}

// Pattern checks on a row's names.
var (
	// codeRE is a wire value: upper snake case.
	codeRE = regexp.MustCompile(`^[A-Z][A-Z0-9_]*$`)

	// goRE is a Go constant name.
	goRE = regexp.MustCompile(`^Code[A-Z][A-Za-z0-9]*$`)
)

// grpcNumber returns the number of the gRPC status named name.
func grpcNumber(name string) (int, bool) {
	names := [...]string{
		"OK",
		"CANCELLED",
		"UNKNOWN",
		"INVALID_ARGUMENT",
		"DEADLINE_EXCEEDED",
		"NOT_FOUND",
		"ALREADY_EXISTS",
		"PERMISSION_DENIED",
		"RESOURCE_EXHAUSTED",
		"FAILED_PRECONDITION",
		"ABORTED",
		"OUT_OF_RANGE",
		"UNIMPLEMENTED",
		"INTERNAL",
		"UNAVAILABLE",
		"DATA_LOSS",
		"UNAUTHENTICATED",
	}
	for i, n := range names {
		if n == name {
			return i, true
		}
	}

	return 0, false
}

// parse decodes src strictly and validates every row: a unique, well-formed code and Go
// name, a doc, an HTTP status, a known gRPC status, retry class and log level, and a
// safe message wherever the row sends one in place of its own. A violation is
// CodeInvalidInput.
func parse(src []byte) ([]code, error) {
	dec := yaml.NewDecoder(bytes.NewReader(src))
	dec.KnownFields(true)

	var currentTaxonomy taxonomy

	err := dec.Decode(&currentTaxonomy)
	if err != nil {
		return nil, apperr.Wrap(err, apperr.CodeInvalidInput, "decode "+SourcePath)
	}

	if len(currentTaxonomy.Codes) == 0 {
		return nil, apperr.InvalidInput(SourcePath + ": no codes")
	}

	seen := map[string]bool{}

	for i := range currentTaxonomy.Codes {
		c := &currentTaxonomy.Codes[i]

		err := validate(c, seen)
		if err != nil {
			return nil, err
		}
	}

	return currentTaxonomy.Codes, nil
}

// validate checks one row against the rules parse documents, resolves its gRPC number
// and records its names in seen.
func validate(errCode *code, seen map[string]bool) error {
	why := formatProblem(errCode)
	if why == "" {
		why = policyProblem(errCode, seen)
	}

	if why != "" {
		return rowError(errCode, why)
	}

	count, ok := grpcNumber(errCode.GRPC)
	if !ok {
		return rowError(
			errCode,
			"grpc "+strconv.Quote(errCode.GRPC)+" is not a gRPC status",
		)
	}

	errCode.GRPCNumber = count
	seen["code "+errCode.Code], seen["go "+errCode.Go] = true, true

	return nil
}

// rowError names the row a rule rejected.
func rowError(c *code, why string) error {
	return apperr.InvalidInput(
		SourcePath + ": code " + strconv.Quote(c.Code) + ": " + why,
	)
}

// formatProblem says which field is malformed, or "" when all are well formed.
func formatProblem(errCode *code) string {
	switch {
	case !codeRE.MatchString(errCode.Code):
		return "the code is not upper snake case"
	case !goRE.MatchString(errCode.Go):
		return "go must be an exported Code<Name> constant"
	case errCode.Doc == "":
		return "doc is empty"
	case errCode.HTTP < minHTTPStatus || errCode.HTTP > maxHTTPStatus:
		return "http is not a status code"
	default:
		return ""
	}
}

// policyProblem says which cross-field rule the row breaks, or "" when none.
func policyProblem(errCode *code, seen map[string]bool) string {
	switch {
	case errCode.Retry != retryTransient && errCode.Retry != retryPermanent &&
		errCode.Retry != retryNone:
		return "retry must be transient, permanent or none"
	case !validLogLevel(errCode.LogLevel):
		return "log_level must be info, warn or error"
	case errCode.FixedClientMessage && errCode.SafeMessage == "":
		return "fixed_client_message needs a safe_message"
	case seen["code "+errCode.Code] || seen["go "+errCode.Go]:
		return "the code or its Go name is declared twice"
	default:
		return ""
	}
}

// validLogLevel reports whether level is one a row may declare, or empty.
func validLogLevel(level string) bool {
	switch level {
	case "", levelInfo, levelWarn, levelError:
		return true
	default:
		return false
	}
}
