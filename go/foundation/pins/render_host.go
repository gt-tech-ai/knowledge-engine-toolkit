package pins

// HostRule is one Renovate hostRules entry: settings for the requests Renovate makes
// to one registry host, such as a longer timeout for a registry whose large package
// documents exceed Renovate's default.
type HostRule struct {
	// MatchHost is the host (or URL prefix) the rule applies to.
	MatchHost string `json:"matchHost" yaml:"matchHost"`

	// HostType scopes the rule to one datasource or platform (omitted when empty).
	HostType string `json:"hostType,omitempty" yaml:"hostType"`

	// Timeout is the request timeout in milliseconds (0 keeps Renovate's default).
	Timeout int `json:"timeout,omitempty" yaml:"timeout"`
}
