package jsonapi

import (
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
)

// MemberSource is the JSON:API error member locating the failure in the request.
const MemberSource = "source"

// MemberPointer is the member of an error's source holding the JSON Pointer into the
// request document.
const MemberPointer = "pointer"

// attributesPointer is the JSON Pointer to a resource's attributes in a request
// document.
const attributesPointer = "/data/attributes"

// badRequestTypeSuffix ends the "@type" of a google.rpc.BadRequest in a protojson Any,
// whatever its type-URL prefix.
const badRequestTypeSuffix = "/google.rpc.BadRequest"

// wholeBody is the google.api.http body value meaning the body is the entire request.
const wholeBody = "*"

// errorOptions is what the ErrorOptions of one TransformError call select.
type errorOptions struct {
	// bodyField is the route's google.api.http body field ("" when it has none).
	bodyField string
}

// ErrorOption customizes TransformError for one route.
type ErrorOption func(*errorOptions)

// WithBodyField tells TransformError the route's google.api.http body (RouteEntry
// .BodyField). A field violation's path is relative to the request message; when the
// body is one of its fields ("policy"), the REST caller wrote that field's content as
// the resource's attributes, so the leading segment is dropped from the pointer. Under
// "*" (the body is the whole request) or with no body field, the path is kept.
func WithBodyField(field string) ErrorOption {
	return func(o *errorOptions) { o.bodyField = field }
}

// fieldViolation is one google.rpc.BadRequest.FieldViolation of an error body.
type fieldViolation struct {
	// field is the violation's field path in the request message ("policy.allowed_models").
	field string

	// description is the violation's description, written for the caller.
	description string
}

// badRequestViolations returns the field violations of the first google.rpc.BadRequest
// among the "details" of a google.rpc.Status rendered as JSON, or nil when there is none.
func badRequestViolations(details any) []fieldViolation {
	for _, item := range stdx.As[[]any](details) {
		detail := stdx.AsMap(item)
		if !strings.HasSuffix(stdx.As[string](detail["@type"]), badRequestTypeSuffix) {
			continue
		}

		raws := stdx.As[[]any](detail["fieldViolations"])
		out := make([]fieldViolation, 0, len(raws))

		for _, raw := range raws {
			violation := stdx.AsMap(raw)

			out = append(out, fieldViolation{
				field:       stdx.As[string](violation["field"]),
				description: stdx.As[string](violation["description"]),
			})
		}

		return out
	}

	return nil
}

// pointerOf returns the JSON Pointer into the request document of the field a violation
// names: the path's segments in protojson lowerCamel under /data/attributes, with the
// route's body field dropped from the front when it is a field name.
func pointerOf(field, bodyField string) string {
	segments := strings.Split(strings.ReplaceAll(field, "[", "."), ".")

	if bodyField != "" && bodyField != wholeBody && len(segments) > 0 &&
		lowerCamel(segments[0]) == lowerCamel(bodyField) {
		segments = segments[1:]
	}

	var pointer strings.Builder

	_, _ = pointer.WriteString(attributesPointer)

	for _, segment := range segments {
		segment = strings.TrimSuffix(segment, "]")
		if segment == "" {
			continue
		}

		_ = pointer.WriteByte('/')
		_, _ = pointer.WriteString(lowerCamel(segment))
	}

	return pointer.String()
}

// lowerCamel renders a snake_case proto field name the way protojson does
// ("allowed_models" becomes "allowedModels"); a name with no underscore, an index among
// them, is unchanged.
func lowerCamel(name string) string {
	var out strings.Builder

	upperNext := false

	for _, char := range name {
		switch {
		case char == '_':
			upperNext = true
		case upperNext:
			_, _ = out.WriteString(strings.ToUpper(string(char)))
			upperNext = false
		default:
			_, _ = out.WriteRune(char)
		}
	}

	return out.String()
}
