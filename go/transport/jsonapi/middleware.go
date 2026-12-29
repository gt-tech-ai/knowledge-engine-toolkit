// Package jsonapi provides HTTP middleware that transforms Vanguard REST responses into
// [JSON:API](https://jsonapi.org/format/) envelopes with the foundation/jsonapi codec.
//
// Only REST requests are transformed (IsRESTRequest); Connect, gRPC, and gRPC-Web pass
// through unchanged. The middleware sits between the HTTP server and Vanguard,
// rewriting response bodies into {data, meta, links, errors} and validating/unwrapping
// the inbound {data:{type,attributes}} request envelope, by the Role of the route the
// consumer's table (codec.Config) matches. A field violation in an error answer becomes a
// JSON:API source pointer relative to the route's body field, and a request the
// transcoder could not bind is answered with fixed text, logged through WithLogger and
// counted through WithMetrics.
//
// The table must match the descriptors the server serves: a route missing from it is
// passed through unenveloped. A composition root calls CheckRoutes with the table and
// the descriptors of every service it serves before Middleware, and refuses to start on
// its error.
package jsonapi

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"strings"

	"connectrpc.com/connect/v2"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	codec "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/jsonapi"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/metrics/noop"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/stdx"
)

// contentTypeJSONAPI is the JSON:API media type set on all transformed
// responses, so a downstream proxy can detect responses that have already been
// transformed.
const contentTypeJSONAPI = "application/vnd.api+json"

// maxBodySize is a safety limit for response buffering. Responses larger
// than this are passed through without transformation.
const maxBodySize = 1 << 20 // 1 MiB

// memberMessage is the error-body member carrying the human-readable message.
const memberMessage = "message"

// bindingFailureMessage is the detail a caller sees for a request Vanguard could not
// bind; the original message (parser internals) is logged, never sent.
const bindingFailureMessage = "the request could not be read"

// bindingFailuresHelp is the help text of the binding-failure counter.
const bindingFailuresHelp = "Requests the transcoder could not bind to their message."

// bindingFailuresMetric counts requests the transcoder could not bind to their message.
const bindingFailuresMetric = "jsonapi_binding_failures_total"

// options is what the Options of one Middleware select.
type options struct {
	// logger receives the original message of a binding failure; nil logs nothing.
	logger interfaces.Logger

	// metrics creates the binding-failure counter.
	metrics interfaces.Metrics
}

// Option customizes Middleware.
type Option func(*options)

// WithLogger sends the original message of a request-binding failure to logger, at the
// level apperr.LogLevel gives INVALID_INPUT, with the method, the path template and an
// INVALID_INPUT AppError holding that message. Without it the message is dropped (the
// caller is answered fixed text either way), and only the failure counter shows it.
func WithLogger(logger interfaces.Logger) Option {
	return func(o *options) { o.logger = logger }
}

// WithMetrics counts request-binding failures as jsonapi_binding_failures_total on
// metrics; the default is the no-op metrics, so an edge wired without it still runs.
func WithMetrics(metrics interfaces.Metrics) Option {
	return func(o *options) { o.metrics = metrics }
}

// edge is the middleware's collaborators for one wrapped handler.
type edge struct {
	// inner is the wrapped handler.
	inner http.Handler

	// logger receives a binding failure's original message; nil logs nothing.
	logger interfaces.Logger

	// failures counts binding failures.
	failures interfaces.Counter

	// bodyFields maps each route (routeKey) to its body field, read from the table once
	// at construction so a request's answers never carry request-derived text.
	bodyFields map[string]string
}

// routeKey identifies a route of the table by its method and path template.
func routeKey(route *codec.RouteEntry) string {
	return route.Method + " " + route.PathTemplate
}

// bodyField is the codec option carrying route's body field.
func (e edge) bodyField(route *codec.RouteEntry) codec.ErrorOption {
	return codec.WithBodyField(e.bodyFields[routeKey(route)])
}

// Middleware wraps an http.Handler with JSON:API response/request
// transformation, driven by the generated operation-keyed route table. Only REST
// requests are transformed; Connect, gRPC, and gRPC-Web pass through unchanged.
//
// Request handling order is match-first: the route is resolved by (method, path)
// before any body handling, so an unmatched path passes through untouched (CheckRoutes,
// run at boot, refuses a table that lacks a route the descriptors bind). A
// matched CREATE/UPDATE route validates + unwraps the inbound
// {data:{type,attributes}} envelope (400 before the handler on a malformed,
// absent, or type-mismatched envelope); other roles pass their body through.
// The response is then transformed by the route's codec.Role — never by guessing
// method/path/data-presence.
//
// Every error answer carries the route's body field (codec.WithBodyField), so a field
// violation's pointer is relative to the document the caller sent. A request Vanguard
// could not bind is answered 400 invalid_argument with fixed text; its original message
// reaches WithLogger's logger, and WithMetrics counts it
// (jsonapi_binding_failures_total) whether or not a logger is wired.
func Middleware(
	inner http.Handler,
	cfg codec.Config,
	opts ...Option,
) http.Handler {
	selected := options{logger: nil, metrics: noop.New()}
	for _, opt := range opts {
		opt(&selected)
	}

	bodyFields := make(map[string]string, len(cfg.Routes))
	for i := range cfg.Routes {
		bodyFields[routeKey(&cfg.Routes[i])] = cfg.Routes[i].BodyField
	}

	served := edge{
		inner:      inner,
		logger:     selected.logger,
		failures:   selected.metrics.Counter(bindingFailuresMetric, bindingFailuresHelp),
		bodyFields: bodyFields,
	}

	return http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		// Match first: resolve the route by (method, path) before touching the
		// body. An unmatched path is not part of the JSON:API surface — pass it
		// through unchanged (body untouched).
		var route codec.RouteEntry

		matched := IsRESTRequest(request)
		if matched {
			route, matched = cfg.MatchRoute(request.Method, request.URL.Path)
		}

		if !matched {
			inner.ServeHTTP(writer, request)

			return
		}

		served.serveRoute(&route, writer, request)
	})
}

// serveRoute unwraps the request, runs the inner handler and envelopes its response.
func (e edge) serveRoute(
	route *codec.RouteEntry,
	writer http.ResponseWriter,
	request *http.Request,
) {
	if route.RequestEnvelope && !e.unwrapRequest(writer, request, route) {
		return
	}

	// Capture the self-link before the inner handler runs, because Vanguard
	// rewrites r.URL.Path from REST to Connect RPC format.
	selfLink := request.URL.Path

	// Disable content encoding so the inner handler returns an uncompressed
	// body we can parse and transform.
	request.Header.Del("Accept-Encoding")

	currentCaptureWriter := &captureWriter{
		w:      writer,
		status: http.StatusOK,
		body:   bytes.Buffer{},
	}
	e.inner.ServeHTTP(currentCaptureWriter, request)

	// Error responses (4xx/5xx) — includes a handler-side protovalidate 400.
	if currentCaptureWriter.status >= http.StatusBadRequest {
		e.writeError(writer, request, route, currentCaptureWriter)

		return
	}

	// DELETE → 204 No Content, regardless of the handler's body.
	if route.Role == codec.RoleDelete {
		writeJSONAPI(writer, http.StatusNoContent, nil)

		return
	}

	writeResource(writer, currentCaptureWriter, route, selfLink)
}

// writeError answers an inner error response as a JSON:API error document. A request
// Vanguard could not bind (bindingFailure) becomes a 400 invalid_argument with fixed
// text, its original message logged and counted; any other error keeps its status.
func (e edge) writeError(
	writer http.ResponseWriter,
	request *http.Request,
	route *codec.RouteEntry,
	captured *captureWriter,
) {
	status, body := captured.status, captured.body.Bytes()

	original, bound := bindingFailure(status, body)
	if bound {
		e.recordBindingFailure(request, route, original)

		status = http.StatusBadRequest
		body = fixedBindingBody()
	}

	writeJSONAPI(
		writer,
		status,
		codec.TransformError(status, body, e.bodyField(route)),
	)
}

// recordBindingFailure counts a binding failure and, when a logger is wired, logs its
// original message once, at the level of INVALID_INPUT.
func (e edge) recordBindingFailure(
	request *http.Request,
	route *codec.RouteEntry,
	original string,
) {
	e.failures.Inc()

	if e.logger == nil {
		return
	}

	logAt(
		e.logger.WithContext(request.Context()),
		apperr.LogLevel(apperr.CodeInvalidInput),
		"request could not be read",
		"method", request.Method,
		"path", route.PathTemplate,
		"error", apperr.New(apperr.CodeInvalidInput, original),
	)
}

// logAt logs msg and its key-value pairs on logger at the severity level.
func logAt(logger interfaces.Logger, level apperr.Severity, msg string, pairs ...any) {
	if level == apperr.SeverityInfo {
		logger.Info(msg, pairs...)

		return
	}

	if level == apperr.SeverityWarn {
		logger.Warn(msg, pairs...)

		return
	}

	logger.Error(msg, pairs...)
}

// unwrapRequest validates a write op's envelope (CREATE/UPDATE). A malformed, absent, or
// type-mismatched envelope is rejected as a JSON:API 400 before the handler runs; a valid
// envelope is unwrapped so the handler sees the flat attributes (protovalidate still runs
// on that unwrapped message downstream — the envelope and field checks compose, neither
// duplicated). It reports whether the request may proceed.
func (e edge) unwrapRequest(
	writer http.ResponseWriter,
	request *http.Request,
	route *codec.RouteEntry,
) bool {
	// Server-request Body is always non-nil (net/http guarantees it; empty
	// bodies read as EOF), so ReadAll is safe here.
	body, err := io.ReadAll(request.Body)

	_ = request.Body.Close()

	if err != nil {
		writeRequestError(writer, "could not read request body", e.bodyField(route))

		return false
	}

	unwrapped, msg := unwrapAndValidate(body, route.ResourceType)
	if msg != "" {
		writeRequestError(writer, msg, e.bodyField(route))

		return false
	}

	request.Body = io.NopCloser(bytes.NewReader(unwrapped))
	request.ContentLength = int64(len(unwrapped))

	return true
}

// writeJSONAPI writes a response under the JSON:API content type.
func writeJSONAPI(writer http.ResponseWriter, status int, body []byte) {
	writer.Header().Set(textContentType, contentTypeJSONAPI)
	writer.Header().Del(textContentLength)
	writer.WriteHeader(status)

	if body != nil {
		_, _ = writer.Write(body)
	}
}

// passThrough forwards the captured response unchanged.
func passThrough(w http.ResponseWriter, cw *captureWriter) {
	w.WriteHeader(cw.status)

	_, _ = w.Write(cw.body.Bytes())
}

// writeResource envelopes a success body. A body too large to buffer safely, or one
// that does not round-trip as JSON, passes through unchanged.
func writeResource(
	writer http.ResponseWriter,
	currentCaptureWriter *captureWriter,
	route *codec.RouteEntry,
	selfLink string,
) {
	if currentCaptureWriter.body.Len() > maxBodySize {
		passThrough(writer, currentCaptureWriter)

		return
	}

	var parsed map[string]any

	err := json.Unmarshal(currentCaptureWriter.body.Bytes(), &parsed)
	if err != nil {
		passThrough(writer, currentCaptureWriter)

		return
	}

	result, status, handled := transformByRole(writer, route, parsed, selfLink)
	if !handled {
		// A missing-resource error was already written.
		return
	}

	out, err := json.Marshal(result)
	if err != nil {
		passThrough(writer, currentCaptureWriter)

		return
	}

	writeJSONAPI(writer, status, out)
}

// transformByRole builds the JSON:API success envelope for a route's codec.Role. It
// returns the transformed document, the HTTP status, and handled=false when it
// has already written a missing-resource 500 to w (CREATE/GET_ONE/UPDATE whose
// handler omitted the declared resource key — the guard: a create can no
// longer silently return meta-only).
func transformByRole(
	writer http.ResponseWriter,
	route *codec.RouteEntry,
	parsed map[string]any,
	selfLink string,
) (result map[string]any, status int, handled bool) {
	resourceConfig := route.Resource()

	switch route.Role {
	case codec.RoleAction:
		// Action endpoints are meta-only — never a data resource.
		return codec.TransformMeta(parsed), http.StatusOK, true

	case codec.RoleList:
		return codec.TransformCollection(
			parsed,
			resourceConfig,
			selfLink,
		), http.StatusOK, true

	case codec.RoleCreate:
		return transformCreate(writer, resourceConfig, parsed, selfLink)

	case codec.RoleGetOne, codec.RoleUpdate, codec.RoleDelete:
		return transformSingle(writer, resourceConfig, parsed, selfLink)
	default:
		// An undeclared role shares the single-resource read below.
	}

	return transformSingle(writer, resourceConfig, parsed, selfLink)
}

// transformSingle envelopes a single-resource read, requiring the declared single
// resource key. (DELETE is answered with 204 before the transform; it reaches here only
// if that changes.)
func transformSingle(
	w http.ResponseWriter,
	resourceConfig codec.ResourceConfig,
	parsed map[string]any,
	selfLink string,
) (document map[string]any, code int, handled bool) {
	if !requireKey(w, parsed, resourceConfig.SingleKey) {
		return nil, 0, false
	}

	return codec.TransformSingleResource(
		parsed,
		resourceConfig,
		selfLink,
	), http.StatusOK, true
}

// requireKey writes the missing-resource error when parsed lacks key.
func requireKey(w http.ResponseWriter, parsed map[string]any, key string) bool {
	if hasKey(parsed, key) {
		return true
	}

	writeMissingResourceError(w, key)

	return false
}

// transformCreate envelopes a create. A collection-only bulk create wraps as a
// collection; the common case is a single created resource → 201 + Location.
func transformCreate(
	writer http.ResponseWriter,
	resourceConfig codec.ResourceConfig,
	parsed map[string]any,
	selfLink string,
) (document map[string]any, code int, handled bool) {
	if resourceConfig.SingleKey == "" && resourceConfig.CollectionKey != "" {
		if !requireKey(writer, parsed, resourceConfig.CollectionKey) {
			return nil, 0, false
		}

		return codec.TransformCollection(
			parsed,
			resourceConfig,
			selfLink,
		), http.StatusCreated, true
	}

	if !requireKey(writer, parsed, resourceConfig.SingleKey) {
		return nil, 0, false
	}

	result := codec.TransformSingleResource(parsed, resourceConfig, selfLink)

	data := stdx.As[map[string]any](result["data"])
	if id, ok := data[textID].(string); ok && id != "" {
		writer.Header().Set("Location", selfLink+"/"+id)
	}

	return result, http.StatusCreated, true
}

// hasKey reports whether a non-empty key is present in the parsed response body.
// An empty key (a resource with no single/collection key) is treated as present
// so the transform proceeds to its meta-only fallback rather than erroring.
func hasKey(parsed map[string]any, key string) bool {
	if key == "" {
		return true
	}

	_, ok := parsed[key]

	return ok
}

// unwrapAndValidate validates an inbound JSON:API request envelope and returns
// the unwrapped attributes body, or a non-empty human-readable message when the
// envelope is malformed/absent/type-mismatched (which the caller writes as a
// 400). A present data.id is threaded into the unwrapped body so Vanguard can
// route an UPDATE to the right resource, mirroring the prior UnwrapRequest.
func unwrapAndValidate(body []byte, resourceType string) (unwrapped []byte, msg string) {
	data, msg := envelopeData(body)
	if msg != "" {
		return nil, msg
	}

	if typ := stdx.As[string](data["type"]); typ != resourceType {
		return nil, "request data.type must be " + resourceType
	}

	attrs, msg := envelopeAttributes(data)
	if msg != "" {
		return nil, msg
	}

	if id, ok := data[textID]; ok {
		attrs[textID] = id
	}

	out, err := json.Marshal(attrs)
	if err != nil {
		return nil, "could not encode request attributes"
	}

	return out, ""
}

// envelopeData parses the document and returns its data object, or why it cannot.
func envelopeData(body []byte) (object map[string]any, problem string) {
	if len(body) == 0 {
		return nil, "request body is required and must be a JSON:API document"
	}

	var parsed map[string]any

	err := json.Unmarshal(body, &parsed)
	if err != nil {
		return nil, "request body is not valid JSON"
	}

	dataRaw, found := parsed["data"]
	if !found {
		return nil, "request must be a JSON:API document with a data member"
	}

	data, found := dataRaw.(map[string]any)
	if !found {
		return nil, "request data member must be an object"
	}

	return data, ""
}

// envelopeAttributes returns data's attributes object, or why it cannot.
func envelopeAttributes(data map[string]any) (object map[string]any, problem string) {
	attrsRaw, found := data["attributes"]
	if !found {
		return nil, "request data.attributes is required"
	}

	attrs, found := attrsRaw.(map[string]any)
	if !found {
		return nil, "request data.attributes must be an object"
	}

	return attrs, ""
}

// bindingFailure reports whether an inner error response is a Vanguard transcoding
// failure to BIND a REST request to its target message, and returns its original
// message. When Vanguard cannot bind a request — an unknown query/path field, an
// unparseable value — it classifies the failure as the Connect code Unknown, which maps
// to HTTP 500. But a request the server could not bind is the CLIENT's fault, so the edge
// answers 400. Application handler errors never use Unknown (they carry apperr codes →
// Internal (13) / NotFound (5) / InvalidArgument (3) → already 400 / …), so a 500 whose
// numeric error code is exactly Unknown is unambiguously a binding failure; every other
// status/code is not. Vanguard writes the code as a NUMBER (the google.rpc.Code enum,
// which connect.Code mirrors), not the string "unknown".
func bindingFailure(status int, body []byte) (message string, bound bool) {
	if status != http.StatusInternalServerError {
		return "", false
	}

	var parsed struct {
		Message string `json:"message"`
		Code    int    `json:"code"`
	}

	if json.Unmarshal(body, &parsed) != nil || parsed.Code != int(connect.CodeUnknown) {
		return "", false
	}

	return parsed.Message, true
}

// fixedBindingBody is the error body a binding failure is answered with: code
// invalid_argument and fixed text, none of the transcoder's own message.
func fixedBindingBody() []byte {
	body, err := json.Marshal(map[string]any{
		codec.MemberCode: "invalid_argument",
		memberMessage:    bindingFailureMessage,
	})
	if err != nil {
		return nil
	}

	return body
}

// writeRequestError writes a JSON:API 400 error document for a bad inbound
// request envelope, in the same shape codec.TransformError produces; bodyField is the
// route's body field option (codec.WithBodyField).
func writeRequestError(
	writer http.ResponseWriter,
	message string,
	bodyField codec.ErrorOption,
) {
	body, err := json.Marshal(map[string]any{
		codec.MemberCode: "invalid_argument",
		memberMessage:    message,
	})
	if err != nil {
		body = nil
	}

	writer.Header().Set(textContentType, contentTypeJSONAPI)
	writer.Header().Del(textContentLength)
	writer.WriteHeader(http.StatusBadRequest)

	_, _ = writer.Write(
		codec.TransformError(http.StatusBadRequest, body, bodyField),
	)
}

// writeMissingResourceError reports a resource response that omitted its declared
// resource as a server error, in the same JSON:API error shape codec.TransformError
// produces for any other 5xx. The key names the protobuf field that was expected,
// which is config data rather than caller input.
func writeMissingResourceError(writer http.ResponseWriter, singleKey string) {
	body, err := json.Marshal(map[string]any{
		codec.MemberCode: "internal",
		memberMessage:    "response carried no " + singleKey + " resource",
	})
	if err != nil {
		body = nil
	}

	writer.Header().Set(textContentType, contentTypeJSONAPI)
	writer.Header().Del(textContentLength)
	writer.WriteHeader(http.StatusInternalServerError)

	_, _ = writer.Write(codec.TransformError(http.StatusInternalServerError, body))
}

// captureWriter intercepts Write and WriteHeader calls from the inner
// handler, buffering the body and status code so the middleware can
// transform the response before sending it to the client.
//
// Header() delegates to the real writer's header map so that:
//   - The inner handler's header modifications are visible to the middleware
//   - Interface assertions (Flusher, etc.) based on the real writer succeed
type captureWriter struct {
	// w is the real response writer; its header map is shared so the inner
	// handler's header writes and interface assertions still work.
	w http.ResponseWriter

	// body buffers the inner handler's response payload for transformation.
	body bytes.Buffer

	// status holds the captured HTTP status code (defaults to 200 OK).
	status int
}

// Header delegates to the real writer's header map.
func (c *captureWriter) Header() http.Header { return c.w.Header() }

// WriteHeader captures the status code instead of sending it immediately.
func (c *captureWriter) WriteHeader(code int) { c.status = code }

// Write buffers the response body instead of sending it immediately.
func (c *captureWriter) Write(b []byte) (int, error) {
	n, err := c.body.Write(b)

	return n, apperr.Wrap(err, apperr.CodeInternal, "buffer response body")
}

// Flush is a no-op that prevents the inner handler from flushing the buffered
// response before the middleware has transformed it.
func (*captureWriter) Flush() {} // no-op; prevents premature flush

// IsRESTRequest returns true if the request appears to be a REST request
// (not Connect, gRPC, or gRPC-Web).
func IsRESTRequest(request *http.Request) bool {
	// Connect protocol announces itself with this header.
	if request.Header.Get("Connect-Protocol-Version") != "" {
		return false
	}

	// gRPC and gRPC-Web use application/grpc* content types.
	ct := request.Header.Get(textContentType)

	return !strings.HasPrefix(ct, "application/grpc")
}
