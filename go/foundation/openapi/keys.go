package openapi

// OpenAPI / JSON:API document keys and shared literal values used by the converter and
// the JSON:API response builder.
const (
	keyRef         = "$ref"
	keySchema      = "schema"
	keyDescription = "description"
	keyName        = "name"
	keyRequired    = "required"
	keyHeader      = "header"
	keyAPIKey      = "apiKey"
	keyAttributes  = "attributes"
	keyData        = "data"
	keyExample     = "example"
	keyMeta        = "meta"
	// textTotalCount is the pagination count a collection envelope's meta carries.
	textTotalCount = "totalCount"
	// suffixMeta names a response's meta component: <Response>Meta.
	suffixMeta = "Meta"
	// keyErrorInfo is the error meta member carrying a google.rpc.ErrorInfo; it equals
	// foundation/jsonapi.MetaErrorInfo, which this package cannot import (same layer).
	keyErrorInfo = "errorInfo"
	// keySource and keyPointer are the error members locating a failure in the request;
	// they equal foundation/jsonapi.MemberSource and MemberPointer (same layer, so not
	// imported).
	keySource     = "source"
	keyPointer    = "pointer"
	keyProperties = "properties"
	keyString     = "string"
	keyType       = "type"
	typeObject    = "object"
	mediaJSON     = "application/json"

	emptyResponseDesc = "Empty response"
)

// statusCodeLen is the length of a three-digit HTTP status response key.
const statusCodeLen = 3
