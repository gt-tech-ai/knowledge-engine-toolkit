package types

import "time"

// Token is an access token a TokenSource minted from a Grant.
type Token struct {
	// Expiry is when the token stops working; zero means it does not expire.
	Expiry time.Time `json:"expiry"`

	// Extra holds provider-specific fields that come with the token (for example a
	// Slack bot user id, or the session token of signed AWS credentials).
	Extra map[string]string `json:"extra,omitempty"`

	// Value is the bearer token (or the signing secret of signed credentials).
	Value Secret `json:"value"`
}
