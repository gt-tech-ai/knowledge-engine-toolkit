package types

import (
	"fmt"
	"time"
)

// Token is an access token a TokenSource minted from a Grant.
type Token struct {
	// Expiry is when the token stops working; zero means it does not expire.
	Expiry time.Time `json:"expiry"`

	// Extra holds non-secret provider-specific fields that come with the token (for
	// example a Slack bot user id). It prints and marshals as is, so a secret never
	// goes here.
	Extra map[string]string `json:"extra,omitempty"`

	// Value is the bearer token (or the signing secret of signed credentials).
	Value Secret `json:"value"`
}

// Format writes the token with its Value masked, whatever the verb: without it, a
// *Token reached through a pointer field under %s would print Value in plaintext (see
// AWSGrant.Format).
func (t Token) Format(state fmt.State, _ rune) {
	_, _ = fmt.Fprintf(state, "{expiry:%s extra:%v value:%v}",
		t.Expiry.Format(time.RFC3339), t.Extra, t.Value)
}
