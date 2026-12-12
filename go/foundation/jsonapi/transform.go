package jsonapi

import (
	"encoding/json"
	"maps"
	"slices"
	"strconv"
	"strings"

	"connectrpc.com/connect/v2"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
)

// TransformSingleResource converts a Vanguard single-resource response to
// JSON:API format.
//
// Input: {"user": {"id":"123", "email":"a@b.com", ...}} Output: {"data": {"type":"users",
// "id":"123", "attributes":{...}}, "links":{"self":"..."}}.
func TransformSingleResource(
	body map[string]any,
	cfg ResourceConfig,
	selfLink string,
) map[string]any {
	raw, found := body[cfg.SingleKey]
	if !found {
		// No resource key found — wrap as meta-only response per JSON:API spec.
		// Action endpoints (e.g. InviteMembers) return status info, not resources.
		return TransformMeta(body)
	}

	resource, found := raw.(map[string]any)
	if !found {
		return body
	}

	data := buildResourceObject(resource, cfg.Type)

	result := map[string]any{"data": data}
	if selfLink != "" {
		result["links"] = map[string]any{"self": selfLink}
	}

	// Collect remaining response fields (other than the resource key)
	// into "meta" per JSON:API spec. This handles responses like
	// GetCurrentUserResponse that include extra fields alongside the
	// primary resource (e.g. currentOrgId, currentOrgMembership).
	meta := make(map[string]any)

	for k, v := range body {
		if k == cfg.SingleKey {
			continue
		}

		meta[k] = v
	}

	if len(meta) > 0 {
		result[textMeta] = meta
	}

	return result
}

// TransformMeta converts a non-resource response to a JSON:API meta-only
// document. Per the JSON:API spec, a valid document must contain at least one
// of: data, errors, or meta. Action endpoints that return status info (not a
// resource) use this format.
//
// Input:  {"sent": 5, "failed": 0, "failedEmails": []}
// Output: {"meta": {"sent": 5, "failed": 0, "failedEmails": []}}.
func TransformMeta(body map[string]any) map[string]any {
	meta := make(map[string]any, len(body))
	maps.Copy(meta, body)

	return map[string]any{textMeta: meta}
}

// TransformCollection converts a Vanguard list response to JSON:API format.
//
// Input: {"users": [...], "pagination": {"nextPageToken":"abc", "totalCount":45,
// "totalIsEstimate":true}, "summary": {...}} Output: {"data": [...], "meta":
// {"totalCount":45, "totalIsEstimate":true, "summary": {...}}, "links":{"self":"...",
// "next":"..."}}.
//
// Every response member other than the collection and the pagination (a summary, a
// latest event, a count) is copied into "meta" under its proto JSON name, as
// TransformSingleResource does for a single resource, so a REST caller receives what a
// gRPC caller does. The pagination counts win a name clash.
func TransformCollection(
	body map[string]any,
	cfg ResourceConfig,
	selfLink string,
) map[string]any {
	var items []any

	// If the collection key is missing (protobuf omits empty repeated
	// fields), treat it as an empty array rather than falling back.
	if raw, ok := body[cfg.CollectionKey]; ok {
		items, ok = raw.([]any)
		if !ok {
			return body
		}
	}

	result := map[string]any{"data": resourceObjects(items, cfg.Type)}

	// Always add self link when available.
	if selfLink != "" {
		result["links"] = collectionLinks(result, body, cfg.PaginationKey, selfLink)
	}

	addMembersToMeta(result, body, cfg.CollectionKey, cfg.PaginationKey)

	return result
}

// addMembersToMeta copies body's members other than skip's into result's meta, keeping
// any member meta already holds (the pagination counts).
func addMembersToMeta(result, body map[string]any, skip ...string) {
	meta := stdx.As[map[string]any](result[textMeta])
	if meta == nil {
		meta = make(map[string]any)
	}

	for member, value := range body {
		if _, taken := meta[member]; taken || slices.Contains(skip, member) {
			continue
		}

		meta[member] = value
	}

	if len(meta) > 0 {
		result[textMeta] = meta
	}
}

// resourceObjects builds each object item's resource, preserving non-object items.
func resourceObjects(items []any, resourceType string) []any {
	data := make([]any, 0, len(items))

	for _, item := range items {
		lookup, ok := item.(map[string]any)
		if !ok {
			data = append(data, item)

			continue
		}

		data = append(data, buildResourceObject(lookup, resourceType))
	}

	return data
}

// collectionLinks builds the links member and maps pagination onto meta in result.
func collectionLinks(
	result, body map[string]any, paginationKey, selfLink string,
) map[string]any {
	links := map[string]any{"self": selfLink}

	lookup := stdx.As[map[string]any](body[paginationKey])
	if paginationKey == "" || lookup == nil {
		return links
	}

	if s, ok := lookup["nextPageToken"].(string); ok && s != "" {
		links["next"] = selfLink + "?page_token=" + s
	}

	if meta := paginationMeta(lookup); len(meta) > 0 {
		result[textMeta] = meta
	}

	return links
}

// paginationMeta copies the count members. The bounded-count "N+" estimate flag is
// forwarded too: protojson emits it only when true, so its presence signals the total
// is capped, and dropping it would hide the estimate from every REST client.
func paginationMeta(pg map[string]any) map[string]any {
	meta := make(map[string]any)

	for _, member := range []string{"totalCount", "totalIsEstimate"} {
		if v, ok := pg[member]; ok {
			meta[member] = v
		}
	}

	return meta
}

// buildResourceObject creates a JSON:API resource object from a flat protobuf
// JSON map, pulling "id" to the top level and putting everything else into
// "attributes". Attribute keys are preserved in camelCase to match the
// OpenAPI-generated TypeScript types and JavaScript conventions.
func buildResourceObject(resource map[string]any, resourceType string) map[string]any {
	obj := map[string]any{"type": resourceType}

	if id, ok := resource[textID]; ok {
		obj[textID] = id
	}

	attrs := make(map[string]any, len(resource))
	for k, v := range resource {
		if k == textID {
			continue
		}

		attrs[k] = v
	}

	// Emitted even when empty: the generated OpenAPI marks `attributes` required on
	// every resource object, so omitting it for an all-default resource would hand
	// the client a document its own generated types say cannot exist.
	obj["attributes"] = attrs

	return obj
}

// TransformError converts a Connect/Vanguard error response body to JSON:API
// error format.
//
// Input:  {"code":5, "message":"user not found"}   (Vanguard: numeric google.rpc.Code)
//
//	or  {"code":"not_found", "message":"user not found"}   (this package's own writers)
//
// Output: {"errors":[{"code":"not_found","status":"404","detail":"user not found"}]}
//
// The member carries up to five fields: "code" (the machine-readable app error code,
// defaulting to "unknown" when the upstream body is empty, unparseable, or carries
// an unrecognized code), "status" (the HTTP status as a string), "detail" (the
// human-readable message) and "meta". "detail" is omitted rather than filled with a
// placeholder when the upstream body carries no message, so a client can tell "no
// message was sent" from "this is the message". No "title" is emitted: it was
// derived from the status code alone and so duplicated "status". The fifth, "source",
// is described below.
//
// "meta" is present only when the body's google.rpc.Status details hold a
// google.rpc.ErrorInfo: meta[MetaErrorInfo] then carries the first one's "reason",
// "domain" and "metadata", so a REST caller can tell one refusal from another sharing
// its status code, as a Connect caller does from the error details. Other detail
// types are not carried.
//
// Vanguard renders a transcoded Connect/gRPC error as a google.rpc.Status whose
// "code" is a NUMBER, so the numeric code is normalized to its canonical connect
// name (see normalizeErrorCode); without that every REST error would degrade to
// "unknown", stripping the machine-readable code every caller keys on.
//
// A google.rpc.BadRequest among the details yields one error member per field
// violation: its "detail" is the violation's description and its "source.pointer" the
// JSON Pointer of the field in the request document (/data/attributes/<field path in
// lowerCamel>), minus the route's body field when WithBodyField names a field of the
// request. Every member repeats the "code", "status" and "meta". Any other body yields
// exactly one error member.
func TransformError(statusCode int, body []byte, opts ...ErrorOption) []byte {
	var options errorOptions

	for _, opt := range opts {
		opt(&options)
	}

	parsed := parseErrorBody(body)
	statusStr := strconv.Itoa(statusCode)

	members := make([]any, 0, max(1, len(parsed.violations)))
	for _, violation := range parsed.violations {
		member := errorMember(parsed.code, statusStr, violation.description, parsed.meta)

		member[MemberSource] = map[string]any{
			MemberPointer: pointerOf(violation.field, options.bodyField),
		}
		members = append(members, member)
	}

	if len(members) == 0 {
		members = append(
			members,
			errorMember(parsed.code, statusStr, parsed.detail, parsed.meta),
		)
	}

	out, err := json.Marshal(map[string]any{"errors": members})
	if err != nil {
		// Should not happen, but return a safe fallback.
		return []byte(`{"errors":[{"code":"unknown","status":"` + statusStr + `"}]}`)
	}

	return out
}

// errorMember builds one JSON:API error object; detail and meta are omitted when empty.
func errorMember(code, status, detail string, meta map[string]any) map[string]any {
	member := map[string]any{
		MemberCode: code,
		"status":   status,
	}

	if detail != "" {
		member["detail"] = detail
	}

	if meta != nil {
		member["meta"] = meta
	}

	return member
}

// parsedError is what parseErrorBody reads from a Connect error body.
type parsedError struct {
	// meta is the error meta of the ErrorInfo detail (see errorInfoMeta), or nil.
	meta map[string]any

	// code is the machine-readable error code; "unknown" when unreadable.
	code string

	// detail is the body's message.
	detail string

	// violations are the field violations of the BadRequest detail, if any.
	violations []fieldViolation
}

// parseErrorBody reads a Connect error body's code, message, ErrorInfo meta (see
// errorInfoMeta) and BadRequest field violations; anything unreadable leaves code
// "unknown", no detail, no meta and no violations.
func parseErrorBody(body []byte) parsedError {
	parsed := parsedError{code: "unknown", meta: nil, detail: "", violations: nil}

	if len(body) == 0 {
		return parsed
	}

	var raw map[string]any

	err := json.Unmarshal(body, &raw)
	if err != nil {
		return parsed
	}

	if c := normalizeErrorCode(raw[MemberCode]); c != "" {
		parsed.code = c
	}

	parsed.detail = stdx.As[string](raw["message"])
	parsed.meta = errorInfoMeta(raw["details"])
	parsed.violations = badRequestViolations(raw["details"])

	return parsed
}

// MetaErrorInfo is the JSON:API error meta member carrying a google.rpc.ErrorInfo's
// reason, domain and metadata.
const MetaErrorInfo = "errorInfo"

// errorInfoTypeSuffix ends the "@type" of a google.rpc.ErrorInfo in a protojson Any,
// whatever its type-URL prefix.
const errorInfoTypeSuffix = "/google.rpc.ErrorInfo"

// errorInfoMeta returns the error meta for the first google.rpc.ErrorInfo among the
// "details" of a google.rpc.Status rendered as JSON, or nil when there is none.
// google.rpc allows at most one ErrorInfo per status, so the first is the only one.
func errorInfoMeta(details any) map[string]any {
	for _, item := range stdx.As[[]any](details) {
		detail := stdx.AsMap(item)
		if strings.HasSuffix(stdx.As[string](detail["@type"]), errorInfoTypeSuffix) {
			return map[string]any{MetaErrorInfo: errorInfoMembers(detail)}
		}
	}

	return nil
}

// errorInfoMembers copies the reason, domain and metadata a google.rpc.ErrorInfo detail
// carries; protojson omits an empty member, so a missing one stays missing.
func errorInfoMembers(detail map[string]any) map[string]any {
	fields := [...]string{"reason", "domain", "metadata"}
	info := make(map[string]any, len(fields))

	for _, field := range fields {
		if value, found := detail[field]; found {
			info[field] = value
		}
	}

	return info
}

// MemberCode is the error-body member carrying the machine-readable error code,
// both in a Connect error body and in a JSON:API error object.
const MemberCode = "code"

// normalizeErrorCode maps the "code" member of an upstream error body to a JSON:API
// machine-readable code string. Two producers reach this: Vanguard renders a
// transcoded Connect/gRPC error as a google.rpc.Status whose code is a NUMBER (the
// google.rpc.Code enum, which connect.Code mirrors 1:1), while this package's own
// error writers pass an already-snake_case string. A string passes through unchanged;
// a number in the valid code range maps to its canonical connect name (5 →
// "not_found", 3 → "invalid_argument", 2 → "unknown", …) — the same vocabulary
// rpc.Sanitize speaks — so REST and Connect callers see identical codes. Any other
// shape (missing, null, out-of-range number) yields "" so TransformError keeps its
// "unknown" default.
func normalizeErrorCode(raw any) string {
	switch v := raw.(type) {
	case string:
		return v
	case float64: // encoding/json unmarshals every JSON number into float64
		n := int(v)
		if n >= int(connect.CodeCanceled) && n <= int(connect.CodeUnauthenticated) {
			return connect.Code(n).String()
		}
	default:
		// No other value changes the outcome.
	}

	return ""
}
