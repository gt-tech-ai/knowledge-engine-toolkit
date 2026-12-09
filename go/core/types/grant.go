package types

// GrantMode names how a provider grants the platform access: the grant family's Kind.
// Each mode has its own secret material; see Grant.
type GrantMode string

const (
	// GrantModeOAuthCode is the OAuth authorization-code flow with PKCE and a rotating
	// refresh token (most SaaS providers).
	GrantModeOAuthCode GrantMode = "oauth_code"

	// GrantModeClientCredentials is an app-only token after admin consent, with no
	// refresh token (Microsoft Graph).
	GrantModeClientCredentials GrantMode = "client_credentials"

	// GrantModeJWTBearer is a service-account assertion, optionally impersonating a
	// subject (Google Workspace domain-wide delegation).
	GrantModeJWTBearer GrantMode = "jwt_bearer"

	// GrantModeAPIKey is a static key or personal access token.
	GrantModeAPIKey GrantMode = "api_key"

	// GrantModeAppInstallation is an app's private key minting installation tokens
	// (a GitHub App); its inline material is Grant.App.
	GrantModeAppInstallation GrantMode = "app_installation"

	// GrantModeAWSAssumeRole is STS AssumeRole with an external id, or a static access
	// key (the S3 connector kinds); its inline material is Grant.AWS.
	GrantModeAWSAssumeRole GrantMode = "aws_assume_role"
)

// GrantStatus is a grant's lifecycle state.
type GrantStatus string

const (
	// GrantActive is a grant that can be used.
	GrantActive GrantStatus = "active"

	// GrantRevoked is a grant the org or the provider revoked; what uses it pauses.
	GrantRevoked GrantStatus = "revoked"

	// GrantError is a grant whose refresh the provider rejected: a permanent state no
	// caller retries until it is granted again.
	GrantError GrantStatus = "error"
)

// Grant is one org's credential for one provider account: on whose authority the
// platform calls the provider. It carries no secret for the modes whose material lives
// in an install store (oauth_code, client_credentials, jwt_bearer, api_key): a
// TokenSource resolves that material by InstallID. Only the two modes KE's connector
// kinds hold inline (aws_assume_role, app_installation) carry it, in AWS or App, and
// only when the consumer sets it from its own decrypted connector record; an install
// store's reads never set either. Every secret is a Secret, so a Grant formatted or
// marshaled leaks nothing; its JSON is therefore a redacted view, never a round trip
// (a masked Secret does not decode), and inline material is only ever set in code.
type Grant struct {
	// AWS is the inline material of an aws_assume_role grant; nil for every other mode
	// and on every install-store read.
	AWS *AWSGrant `json:"aws,omitempty"`

	// App is the inline material of an app_installation grant; nil for every other mode
	// and on every install-store read.
	App *AppGrant `json:"app,omitempty"`

	// ID identifies this grant record: the key InstallStore.Get and SetStatus take.
	ID string `json:"id"`

	// Org is the organization the grant belongs to; a grant never serves another org.
	Org string `json:"org"`

	// Provider names the provider granting access (for example "graph", "github").
	Provider string `json:"provider"`

	// Account is the provider's tenant, workspace or organization id the grant covers.
	Account string `json:"account"`

	// Mode is how the provider grants access; a TokenSource dispatches on it. KE's
	// connector kinds do not read it: each kind takes the material it needs (AWS or
	// App) and refuses a grant without it.
	Mode GrantMode `json:"mode"`

	// Status is the grant's lifecycle state.
	Status GrantStatus `json:"status"`

	// InstallID is the key a TokenSource resolves the sealed material by. An install
	// store sets it on every read of a non-inline mode (it equals ID when the consumer
	// keeps one grant per install); it is empty for a grant whose material is inline.
	InstallID string `json:"install_id,omitempty"`

	// Scopes are the provider scopes the grant holds.
	Scopes []string `json:"scopes,omitempty"`
}
